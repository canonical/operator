# Copyright 2025 Canonical Ltd.
#
# Licensed under the Apache License, Version 2.0 (the "License"); you may not use this
# file except in compliance with the License. You may obtain a copy of the License at
#
# http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software distributed under
# the License is distributed on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF
# ANY KIND, either express or implied. See the License for the specific language
# governing permissions and limitations under the License.

"""OTLP exporter for the ops-tracing extension."""

from __future__ import annotations

import http.client
import logging
import pathlib
import ssl
import threading
import time
import urllib.error
import urllib.request
from typing import Sequence

from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult

from . import _otlp_json
from ._buffer import Buffer

EXPORT_TIMEOUT: int | float = 1  # seconds
"""How much time to give OTLP span exporter to push traces to the backend."""

SENDOUT_FACTOR: int = 10
"""How many buffered chunks to send out for each incoming chunk."""

PAYLOAD_REJECTED: frozenset[int] = frozenset({400, 413, 415, 422})
"""HTTP statuses that mean the collector will never accept this chunk.

Other failures, such as authentication, routing, or availability problems, may
be fixed later, so the chunk is kept and tried again.
"""

logger = logging.getLogger(__name__)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Don't follow redirects, so that a 3xx response raises an HTTPError.

    urllib follows a 301, 302 or 303 by sending a GET without the body, so a
    successful response after the redirect doesn't mean the collector got the data.
    """

    def redirect_request(self, *args: object, **kwargs: object) -> None:
        return None


def _urlopen(
    request: urllib.request.Request, *, context: ssl.SSLContext | None, timeout: float
) -> http.client.HTTPResponse:
    """Open the request without following redirects."""
    handlers: list[urllib.request.BaseHandler] = [_NoRedirect()]
    if context is not None:
        handlers.append(urllib.request.HTTPSHandler(context=context))
    return urllib.request.build_opener(*handlers).open(request, timeout=timeout)


# We should really be using TLSv1_3.
# However at least this deployment option doesn't support 1.3 yet
# https://github.com/canonical/tempo-coordinator-k8s-operator/issues/146
#
# Integration provider                   Requirer                           Interface
# s3-integrator:s3-credentials           tempo:s3                           s3
# s3-integrator:s3-integrator-peers      s3-integrator:s3-integrator-peers  s3-integrator-peers
# self-signed-certificates:certificates  tempo:certificates                 tls-certificates
# self-signed-certificates:send-ca-cert  tracing-tester:receive-ca-cert     certificate_transfer
# tempo:peers                            tempo:peers                        tempo_peers
# tempo:tempo-cluster                    tempo-worker:tempo-cluster         tempo_cluster
# tempo:tracing                          tracing-tester:charm-tracing       tracing


class BufferingSpanExporter(SpanExporter):
    """Buffers and sends out trace data."""

    cache: dict[str | None, ssl.SSLContext]
    bad_ca: str | None
    """A CA list that could not be loaded, so that it is only reported once."""

    def __init__(self, buffer_path: pathlib.Path):
        self.buffer = Buffer(buffer_path)
        self.lock = threading.Lock()
        self.cache = {}
        self.bad_ca = None

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        """Export a batch of telemetry data.

        Note that this function cannot be instrumented to avoid data loops or recursion.
        """
        try:
            # Notes:
            # This function is called in a helper thread, which is daemonic.
            # When the dispatch is done, telemetry is shut down, causing the main thread to wait.
            # We don't want the main thread to wait for longer than 10s.
            # Margins:
            # - 1s safety margin
            # - 1s for buffered data time overhang
            # - 2s for live data
            # We don't distinguish between an export in background or due to shutdown.
            # We'll limit the running time of each export to (10 - 4) seconds.
            deadline = time.monotonic() + 6

            assert spans  # ruff: ignore[assert]  # The BatchSpanProcessor won't call us if there's no data.
            rv = self.buffer.pushpop((_otlp_json.encode_spans(spans), _otlp_json.CONTENT_TYPE))
            assert rv  # ruff: ignore[assert]  # We've just pushed something in.
            # A chunk that wasn't sent stays at the front of the buffer, so stop rather
            # than offer it again: the collector is down, throttling us, or not set up yet.
            if not self.do_export(*rv):
                return SpanExportResult.SUCCESS

            for _ in range(SENDOUT_FACTOR - 1):
                if time.monotonic() > deadline:
                    break
                if not (rv := self.buffer.pushpop()):
                    break
                if not self.do_export(*rv):
                    break

            return SpanExportResult.SUCCESS
        except Exception:
            logger.exception('Exporting trace data')
            raise

    def ssl_context(self, ca: str | None) -> ssl.SSLContext:
        """Create an SSL context with our CA list and settings."""
        if context := self.cache.get(ca):
            return context
        context = self._ssl_context(ca)
        self.cache.clear()
        self.cache[ca] = context
        return context

    def _ssl_context(self, ca: str | None) -> ssl.SSLContext:
        context = ssl.create_default_context(cadata=ca)
        context.minimum_version = ssl.TLSVersion.TLSv1_2  # See comment at the top of module
        context.set_alpn_protocols(['http/1.1'])
        # The partial chain flag allows trusting intermediate CAs in the CA list
        # without the matching root CA.
        # Enabled by default in Python 3.13+, needed explicitly before that.
        context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
        # Can't use strict certificate chain validation until our self-signed ca is fixed
        # https://github.com/canonical/self-signed-certificates-operator/issues/330
        # https://github.com/canonical/tls-certificates-interface/pull/333
        # Enabled by default in Python 3.13+, so must be explicitly cleared.
        context.verify_flags &= ~ssl.VERIFY_X509_STRICT
        return context

    def do_export(self, buffered_id: int, data: bytes, mime: str) -> bool:
        """Export buffered data and remove it from the buffer on success.

        Returns:
            Whether the data left the buffer, either because the collector accepted it
            or because the collector will never accept it.
        """
        config = self.buffer.load_destination()
        if not config.url:
            return False

        if not config.url.startswith(('http://', 'https://')):
            raise ValueError(f'{config.url=} must be an HTTP or HTTPS URL')

        context = None
        if config.url.startswith('https://'):
            if config.ca is not None and config.ca == self.bad_ca:
                return False
            try:
                context = self.ssl_context(config.ca)
            except (ssl.SSLError, TypeError, ValueError) as e:
                # The data stays in the buffer until a usable CA list is provided.
                self.bad_ca = config.ca
                logger.error(
                    'Cannot load the CA list for the tracing collector at %s: %s', config.url, e
                )
                return False

        try:
            with _urlopen(
                urllib.request.Request(  # ruff: ignore[suspicious-url-open-usage]
                    config.url,
                    data=data,
                    headers={'Content-Type': mime},
                    method='POST',
                ),
                context=context,
                timeout=EXPORT_TIMEOUT,
            ):
                pass
        except urllib.error.HTTPError as e:
            # Close the error itself, not only its body, so that it doesn't leak a ResourceWarning.
            with e:
                resp = e.read(1000)
            logger.error(
                'Tracing collector at %s rejected our data, e.code=%r resp=%r',
                config.url,
                e.code,
                resp,
            )
            if e.code in PAYLOAD_REJECTED:
                # The buffer always offers the oldest important chunk first, so a chunk
                # that is never going to be accepted would block everything behind it.
                self.buffer.remove(buffered_id)
                return True
            return False
        except OSError:
            # URLError, TimeoutError, SSLError, socket.error
            # We silence these errors, as a misconfigured system would produce too many.
            return False
        except Exception:
            logger.exception('Failed to send trace data out')
            return False
        self.buffer.remove(buffered_id)
        return True

    def shutdown(self) -> None:
        """Shut down the exporter."""
        pass

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        """No-op, as the real exporter doesn't buffer."""
        return True

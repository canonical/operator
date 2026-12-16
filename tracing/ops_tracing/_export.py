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

import contextlib
import functools
import http.client
import logging
import pathlib
import socket
import ssl
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Sequence

from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult

from . import _otlp_json
from ._buffer import Buffer

EXPORT_TIMEOUT: int | float = 1  # seconds
"""How much time to give OTLP span exporter to push traces to the backend."""

REQUEST_TIMEOUT: int | float = 2  # seconds
"""How much time to give a whole request, as opposed to each socket operation."""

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


class _RequestLimit:
    """Shuts a request's socket down when the request as a whole takes too long.

    The socket timeout only limits each socket operation, so a collector that keeps
    sending a little at a time could otherwise hold a request open for much longer.
    """

    def __init__(self, seconds: float):
        self._lock = threading.Lock()
        self._sock: socket.socket | None = None
        self.expired = False
        self._timer = threading.Timer(seconds, self._expire)
        self._timer.daemon = True
        self._timer.start()

    def connected(self, sock: socket.socket) -> None:
        # urllib detaches the socket from the connection before the response is read.
        with self._lock:
            self._sock = sock
            if self.expired:
                self._shutdown(sock)

    def cancel(self) -> None:
        self._timer.cancel()

    def _expire(self) -> None:
        with self._lock:
            self.expired = True
            if self._sock is not None:
                self._shutdown(self._sock)

    @staticmethod
    def _shutdown(sock: socket.socket) -> None:
        with contextlib.suppress(OSError):
            sock.shutdown(socket.SHUT_RDWR)


def _create_connection(*args: Any, limit: _RequestLimit, **kwargs: Any) -> socket.socket:
    # Handing the socket over before connect() returns also limits a proxy's CONNECT reply.
    sock = socket.create_connection(*args, **kwargs)
    limit.connected(sock)
    return sock


class _HTTPConnection(http.client.HTTPConnection):
    def __init__(self, *args: Any, limit: _RequestLimit, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self._limit = limit
        self._create_connection = functools.partial(_create_connection, limit=limit)

    def connect(self) -> None:
        super().connect()
        self._limit.connected(self.sock)


class _HTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, *args: Any, limit: _RequestLimit, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self._limit = limit
        self._create_connection = functools.partial(_create_connection, limit=limit)

    def connect(self) -> None:
        super().connect()
        self._limit.connected(self.sock)


class _HTTPHandler(urllib.request.HTTPHandler):
    def __init__(self, limit: _RequestLimit):
        super().__init__()
        self._limit = limit

    def http_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
        return self.do_open(functools.partial(_HTTPConnection, limit=self._limit), req)


class _HTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, context: ssl.SSLContext, limit: _RequestLimit):
        super().__init__(context=context)
        self._ssl_context = context
        self._limit = limit

    def https_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
        return self.do_open(
            functools.partial(_HTTPSConnection, limit=self._limit), req, context=self._ssl_context
        )


def _urlopen(
    request: urllib.request.Request,
    *,
    context: ssl.SSLContext | None,
    timeout: float,
    limit: _RequestLimit,
) -> http.client.HTTPResponse:
    """Open the request without following redirects, with a limit on how long it may take."""
    handlers: list[urllib.request.BaseHandler] = [_NoRedirect(), _HTTPHandler(limit)]
    if context is not None:
        handlers.append(_HTTPSHandler(context, limit))
    try:
        response = urllib.request.build_opener(*handlers).open(request, timeout=timeout)
    except http.client.HTTPException as e:
        if limit.expired:
            # The response was cut short, which is a timeout rather than a broken collector.
            raise TimeoutError('The request took too long') from e
        raise
    if limit.expired:
        # http.client takes the end of the stream for the end of the headers.
        response.close()
        raise TimeoutError('The request took too long')
    return response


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
            # - 2s (REQUEST_TIMEOUT) for a request that starts just before the deadline
            # - 1s spare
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

        limit = _RequestLimit(REQUEST_TIMEOUT)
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
                limit=limit,
            ):
                pass
        except urllib.error.HTTPError as e:
            resp = b''
            # The body may be cut short, for example when the request takes too long.
            # Close the error itself, not only its body, so that it doesn't leak a ResourceWarning.
            with contextlib.suppress(OSError, http.client.HTTPException), e:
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
            # The chunk stays in the buffer even if the collector may already have it (the
            # reply came too late): OTLP accepts duplicate data as the price of not losing it.
            return False
        except Exception:
            logger.exception('Failed to send trace data out')
            return False
        finally:
            limit.cancel()
        self.buffer.remove(buffered_id)
        return True

    def shutdown(self) -> None:
        """Shut down the exporter."""
        pass

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        """No-op, as the real exporter doesn't buffer."""
        return True

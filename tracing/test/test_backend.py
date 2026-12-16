# Copyright 2025 Canonical Ltd.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
# http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

from __future__ import annotations

import email.message
import http.server
import io
import logging
import pathlib
import socket
import ssl
import threading
import urllib.error
import urllib.request
from typing import Generator
from unittest.mock import ANY, MagicMock, patch

import pytest
from opentelemetry.trace import get_tracer_provider

import ops_tracing
from ops_tracing import _backend, _export
from ops_tracing._buffer import Destination
from ops_tracing._export import BufferingSpanExporter


def test_unset_destination(setup_tracing: None):
    assert _backend._exporter
    ops_tracing.set_destination(None, None)
    assert _backend._exporter.buffer.load_destination() == Destination(None, None)


def test_set_destination(setup_tracing: None):
    assert _backend._exporter
    ops_tracing.set_destination('http://example.com', None)
    assert _backend._exporter.buffer.load_destination() == Destination('http://example.com', None)


def test_set_destination_again(setup_tracing: None):
    assert _backend._exporter

    with patch.object(
        _backend._exporter.buffer,
        'save_destination',
        wraps=_backend._exporter.buffer.save_destination,
    ) as mock_dst:
        ops_tracing.set_destination('http://example.com/foo', None)
        ops_tracing.set_destination('http://example.com/foo', None)

    assert mock_dst.call_count == 1


@pytest.mark.parametrize('url', ['file:///etc/passwd', 'gopher://aaa'])
def test_set_destination_invalid_url(setup_tracing: None, url: str):
    assert _backend._exporter
    with pytest.raises(ValueError):
        ops_tracing.set_destination(url, None)


def test_juju_topology_labels(setup_tracing: None):
    get_tracer_provider()
    assert {**get_tracer_provider()._resource._attributes} == {  # type: ignore
        'telemetry.sdk.language': 'python',
        'telemetry.sdk.name': 'opentelemetry',
        'telemetry.sdk.version': ANY,
        'service.namespace': '4242',
        'service.namespace.name': 'test-model',
        'service.name': 'testapp',
        'service.instance.id': '42',
        'charm': 'testcharm',
        'charm_type': 'DummyCharm',
        'juju_model': 'test-model',
        'juju_model_uuid': '4242',
        'juju_application': 'testapp',
        'juju_unit': 'testapp/42',
    }


def test_exporter_ssl_context(tmp_path: pathlib.Path):
    exporter = BufferingSpanExporter(tmp_path / 'buffer')
    context = exporter.ssl_context(None)
    assert context.minimum_version == ssl.TLSVersion.TLSv1_2
    assert context.verify_flags & ssl.VERIFY_X509_PARTIAL_CHAIN
    assert not (context.verify_flags & ssl.VERIFY_X509_STRICT)


def test_exporter_http_error_log_format(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture):
    """HTTPError responses log the URL, status, and truncated body without a traceback."""
    exporter = BufferingSpanExporter(tmp_path / 'buffer')
    url = 'http://collector.example/v1/traces'
    exporter.buffer.save_destination(Destination(url, None))

    long_body = b'x' * 5000
    http_error = urllib.error.HTTPError(
        url,
        503,
        'Service Unavailable',
        email.message.Message(),
        io.BytesIO(long_body),
    )

    with patch('ops_tracing._export._urlopen', side_effect=http_error), caplog.at_level(
        logging.ERROR, logger='ops_tracing._export'
    ):
        exporter.do_export(buffered_id=0, data=b'\x00', mime='application/x-protobuf')

    rejected = [r for r in caplog.records if 'rejected our data' in r.getMessage()]
    assert len(rejected) == 1
    record = rejected[0]
    assert record.levelno == logging.ERROR
    # `logger.error(...)` should not attach exception info -- we have the status code.
    assert record.exc_info is None
    message = record.getMessage()
    assert url in message
    assert 'e.code=503' in message
    # The body must be capped at 1000 bytes to bound log size.
    assert repr(b'x' * 1000) in message
    assert repr(b'x' * 1001) not in message


def test_exporter_http_error_without_a_body(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
):
    class Body(io.BytesIO):
        def read(self, *args: object) -> bytes:
            raise BrokenPipeError

    exporter = BufferingSpanExporter(tmp_path / 'buffer')
    url = 'http://collector.example/v1/traces'
    exporter.buffer.save_destination(Destination(url, None))
    http_error = urllib.error.HTTPError(url, 503, 'Busy', email.message.Message(), Body())

    with patch('ops_tracing._export._urlopen', side_effect=http_error), caplog.at_level(
        logging.ERROR, logger='ops_tracing._export'
    ):
        exporter.do_export(buffered_id=0, data=b'\x00', mime='application/x-protobuf')

    assert "e.code=503 resp=b''" in caplog.text


@pytest.fixture
def slow_collector(request: pytest.FixtureRequest) -> Generator[str]:
    """A collector that sends the start of a response, then a little more every 50ms."""
    start, more = request.param
    stop = threading.Event()

    def serve():
        try:
            connection, _ = listener.accept()
        except OSError:
            return
        with connection:
            try:
                connection.recv(65536)
                connection.sendall(start)
                while not stop.wait(0.05):
                    connection.sendall(more)
            except OSError:
                pass

    with socket.create_server(('127.0.0.1', 0)) as listener:
        threading.Thread(target=serve, daemon=True).start()
        yield f'http://127.0.0.1:{listener.getsockname()[1]}/v1/traces'
        stop.set()


@pytest.mark.parametrize(
    'slow_collector',
    [
        pytest.param((b'HTTP/1.1 2', b'0'), id='status'),
        pytest.param((b'HTTP/1.1 200 OK\r\n', b'X-Slow: a\r\n'), id='headers'),
        pytest.param((b'HTTP/1.1 503 Busy\r\nContent-Length: 5000\r\n\r\n', b'x'), id='body'),
        pytest.param(
            (b'HTTP/1.1 503 Busy\r\nTransfer-Encoding: chunked\r\n\r\n1388\r\n', b'x'),
            id='chunked-body',
        ),
    ],
    indirect=True,
)
def test_exporter_gives_up_on_a_slow_response(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    slow_collector: str,
):
    """Each socket read is quick enough, but the request as a whole takes too long."""
    _assert_gives_up(tmp_path, monkeypatch, caplog, slow_collector)


@pytest.mark.parametrize(
    'slow_collector', [pytest.param((b'HTTP/1.1 2', b'0'), id='connect')], indirect=True
)
def test_exporter_gives_up_on_a_slow_proxy(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    slow_collector: str,
):
    """The proxy answers the CONNECT request for an HTTPS collector a little at a time."""
    for name in ('no_proxy', 'NO_PROXY', 'HTTPS_PROXY'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv('https_proxy', slow_collector.removesuffix('/v1/traces'))
    _assert_gives_up(tmp_path, monkeypatch, caplog, 'https://collector.invalid/v1/traces')


def _assert_gives_up(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    url: str,
):
    monkeypatch.setattr(_export, 'REQUEST_TIMEOUT', 0.2)
    exporter = BufferingSpanExporter(tmp_path / 'buffer')
    exporter.buffer.save_destination(Destination(url, None))
    rv = exporter.buffer.pushpop((b'{}', 'application/json'))
    assert rv

    errors: list[Exception] = []

    def export():
        try:
            exporter.do_export(*rv)
        except Exception as e:
            errors.append(e)

    # A thread, so that the test fails rather than hangs if the request isn't limited.
    thread = threading.Thread(target=export, daemon=True)
    thread.start()
    thread.join(timeout=5)

    assert not thread.is_alive()
    assert not errors
    assert exporter.buffer.pushpop() == rv
    assert not [r for r in caplog.records if r.exc_info]


def _http_error(url: str, code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(url, code, 'error', email.message.Message(), io.BytesIO(b'body'))


@pytest.mark.parametrize(
    'code,kept',
    [
        (400, False),
        (413, False),
        (415, False),
        (422, False),
        (401, True),
        (404, True),
        (429, True),
        (503, True),
    ],
)
def test_exporter_rejected_payload_is_dropped(tmp_path: pathlib.Path, code: int, kept: bool):
    """A chunk the collector will never accept is removed so that it does not block the rest."""
    exporter = BufferingSpanExporter(tmp_path / 'buffer')
    url = 'http://collector.example/v1/traces'
    exporter.buffer.save_destination(Destination(url, None))
    rv = exporter.buffer.pushpop((b'\x00', 'application/json'))
    assert rv

    with patch('ops_tracing._export._urlopen', side_effect=_http_error(url, code)):
        exporter.do_export(*rv)

    assert (exporter.buffer.pushpop() is not None) is kept


@pytest.mark.parametrize('ca', ['FIRST\nSECOND', 'héllo'])
def test_exporter_invalid_ca_is_reported_once(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture, ca: str
):
    exporter = BufferingSpanExporter(tmp_path / 'buffer')
    url = 'https://collector.example/v1/traces'
    exporter.buffer.save_destination(Destination(url, ca))
    rv = exporter.buffer.pushpop((b'\x00', 'application/json'))
    assert rv

    with patch('ops_tracing._export._urlopen') as urlopen, caplog.at_level(
        logging.ERROR, logger='ops_tracing._export'
    ):
        exporter.do_export(*rv)
        exporter.do_export(*rv)

    urlopen.assert_not_called()
    errors = [r for r in caplog.records if 'Cannot load the CA list' in r.getMessage()]
    assert len(errors) == 1
    assert errors[0].exc_info is None
    # The data is kept until a usable CA list is provided.
    assert exporter.buffer.pushpop() == rv


def test_exporter_retries_after_ca_change(tmp_path: pathlib.Path):
    exporter = BufferingSpanExporter(tmp_path / 'buffer')
    url = 'https://collector.example/v1/traces'
    exporter.buffer.save_destination(Destination(url, 'not a CA list'))
    rv = exporter.buffer.pushpop((b'\x00', 'application/json'))
    assert rv

    with patch('ops_tracing._export._urlopen') as urlopen:
        exporter.do_export(*rv)
        urlopen.assert_not_called()

        exporter.buffer.save_destination(Destination(url, 'a different CA list'))
        with patch.object(exporter, 'ssl_context', return_value=ssl.create_default_context()):
            exporter.do_export(*rv)

    urlopen.assert_called_once()
    assert exporter.buffer.pushpop() is None


def _exporter_with_backlog(tmp_path: pathlib.Path, chunks: int) -> BufferingSpanExporter:
    exporter = BufferingSpanExporter(tmp_path / 'buffer')
    exporter.buffer.save_destination(Destination('http://collector.example/v1/traces', None))
    for _ in range(chunks):
        exporter.buffer.pushpop((b'{}', 'application/json'))
    return exporter


@pytest.mark.parametrize('code', [503, 429, None])
def test_export_stops_at_the_first_chunk_not_sent(tmp_path: pathlib.Path, code: int | None):
    """A chunk that wasn't sent is the oldest, so trying again would only resend it."""
    exporter = _exporter_with_backlog(tmp_path, 3)

    def urlopen_result(request: urllib.request.Request, **kwargs: object) -> MagicMock:
        if code is None:
            raise urllib.error.URLError('unreachable')
        raise _http_error(request.full_url, code)

    with patch('ops_tracing._export._urlopen', side_effect=urlopen_result) as urlopen, patch(
        'ops_tracing._otlp_json.encode_spans', return_value=b'{}'
    ):
        exporter.export([ANY])

    urlopen.assert_called_once()


def test_export_without_destination_sends_nothing(tmp_path: pathlib.Path):
    exporter = BufferingSpanExporter(tmp_path / 'buffer')
    exporter.buffer.pushpop((b'{}', 'application/json'))

    with patch('ops_tracing._export._urlopen') as urlopen, patch(
        'ops_tracing._otlp_json.encode_spans', return_value=b'{}'
    ):
        exporter.export([ANY])

    urlopen.assert_not_called()


@pytest.mark.parametrize('code', [None, 400])
def test_export_sends_the_backlog(tmp_path: pathlib.Path, code: int | None):
    """Chunks that leave the buffer, sent or rejected for good, let the next one go out."""
    exporter = _exporter_with_backlog(tmp_path, 2)

    def urlopen_result(request: urllib.request.Request, **kwargs: object) -> MagicMock:
        if code is None:
            return MagicMock()
        # Each response needs its own error, because the exporter closes the body.
        raise _http_error(request.full_url, code)

    with patch('ops_tracing._export._urlopen', side_effect=urlopen_result) as urlopen, patch(
        'ops_tracing._otlp_json.encode_spans', return_value=b'{}'
    ):
        exporter.export([ANY])

    assert urlopen.call_count == 3
    assert exporter.buffer.pushpop() is None


class _Collector(http.server.BaseHTTPRequestHandler):
    """Answer POSTs to `/v1/traces` with `status`, redirecting to `/new` if it's a 3xx."""

    status = 200
    received: list[tuple[str, str, int]]

    def _reply(self, status: int) -> None:
        self.send_response(status)
        if 300 <= status < 400:
            self.send_header('Location', '/new/v1/traces')
        self.send_header('Content-Length', '0')
        self.end_headers()

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers.get('Content-Length', 0)))
        self.received.append(('POST', self.path, len(body)))
        self._reply(self.status if self.path == '/v1/traces' else 200)

    def do_GET(self) -> None:
        self.received.append(('GET', self.path, 0))
        self._reply(200)


@pytest.fixture
def collector():
    """A local collector; set `status` on the returned handler class to change its reply."""
    handler = type('Collector', (_Collector,), {'received': []})
    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server, handler
    server.shutdown()
    server.server_close()
    thread.join()


@pytest.mark.parametrize('code', [301, 302, 303, 307, 308])
def test_exporter_keeps_the_chunk_after_a_redirect(
    tmp_path: pathlib.Path, collector: tuple[http.server.HTTPServer, type[_Collector]], code: int
):
    """A redirect isn't followed, because urllib would turn a 301, 302 or 303 into a GET."""
    server, handler = collector
    handler.status = code
    exporter = BufferingSpanExporter(tmp_path / 'buffer')
    url = f'http://127.0.0.1:{server.server_address[1]}/v1/traces'
    exporter.buffer.save_destination(Destination(url, None))
    rv = exporter.buffer.pushpop((b'{}', 'application/json'))
    assert rv

    assert exporter.do_export(*rv) is False

    assert handler.received == [('POST', '/v1/traces', 2)]
    assert exporter.buffer.pushpop() == rv


def test_exporter_sends_to_a_real_collector(
    tmp_path: pathlib.Path, collector: tuple[http.server.HTTPServer, type[_Collector]]
):
    server, handler = collector
    exporter = BufferingSpanExporter(tmp_path / 'buffer')
    url = f'http://127.0.0.1:{server.server_address[1]}/v1/traces'
    exporter.buffer.save_destination(Destination(url, None))
    rv = exporter.buffer.pushpop((b'{}', 'application/json'))
    assert rv

    assert exporter.do_export(*rv) is True

    assert handler.received == [('POST', '/v1/traces', 2)]
    assert exporter.buffer.pushpop() is None

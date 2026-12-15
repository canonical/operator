# Copyright 2021 Canonical Ltd.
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

"""Run (some) unit tests against a real Pebble server.

Set the RUN_REAL_PEBBLE_TESTS environment variable to run these tests
against a real Pebble server. For example, in one terminal, run Pebble:

$ PEBBLE=~/pebble pebble run --http=:4000
2021-09-20T04:10:34.934Z [pebble] Started daemon

In another terminal, run the tests:

$ source .tox/unit/bin/activate
$ RUN_REAL_PEBBLE_TESTS=1 PEBBLE=~/pebble pytest test/test_real_pebble.py -v
$ deactivate

TestMockPebbleMatchesRealPebble doesn't use the PEBBLE or PEBBLE_SOCKET
server. It starts a Pebble of its own for each test, so it needs the pebble
binary on the PATH.
"""

from __future__ import annotations

import contextlib
import functools
import io
import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import threading
import time
import typing
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable, Generator

import pytest

import ops
import ops.testing
from ops import pebble

from .test_testing import PebbleNoticesMixin, PebbleStorageAPIsTestMixin


def get_socket_path() -> str:
    socket_path = os.getenv('PEBBLE_SOCKET')
    pebble_path = os.getenv('PEBBLE')
    if not socket_path and pebble_path:
        assert isinstance(pebble_path, str)
        socket_path = os.path.join(pebble_path, '.pebble.socket')
    assert socket_path, 'PEBBLE or PEBBLE_SOCKET must be set if RUN_REAL_PEBBLE_TESTS set'
    return socket_path


@pytest.fixture
def client():
    return pebble.Client(socket_path=get_socket_path())


@pytest.mark.skipif(
    os.getenv('RUN_REAL_PEBBLE_TESTS') != '1',
    reason='RUN_REAL_PEBBLE_TESTS not set',
)
class TestRealPebble:
    def test_checks_and_health(self, client: pebble.Client):
        client.add_layer(
            'layer',
            {
                'checks': {
                    'bad': {
                        'override': 'replace',
                        'level': 'ready',
                        'period': '50ms',
                        'threshold': 2,
                        'exec': {
                            'command': 'sleep x',
                        },
                    },
                    'good': {
                        'override': 'replace',
                        'level': 'alive',
                        'period': '50ms',
                        'exec': {
                            'command': 'echo foo',
                        },
                    },
                    'other': {
                        'override': 'replace',
                        'exec': {
                            'command': 'echo bar',
                        },
                    },
                },
            },
            combine=True,
        )

        # Checks should all be "up" initially
        checks = client.get_checks()
        assert len(checks) == 3
        assert checks[0].name == 'bad'
        assert checks[0].level == pebble.CheckLevel.READY
        assert checks[0].status == pebble.CheckStatus.UP
        assert checks[0].successes is not None and checks[0].successes >= 0
        assert checks[1].name == 'good'
        assert checks[1].level == pebble.CheckLevel.ALIVE
        assert checks[1].status == pebble.CheckStatus.UP
        assert checks[1].successes is not None and checks[1].successes >= 0
        assert checks[2].name == 'other'
        assert checks[2].level == pebble.CheckLevel.UNSET
        assert checks[2].status == pebble.CheckStatus.UP
        assert checks[2].successes is not None and checks[2].successes >= 0

        # And /v1/health should return "healthy"
        health = self._get_health()
        assert health == {
            'result': {'healthy': True},
            'status': 'OK',
            'status-code': 200,
            'type': 'sync',
        }

        # After two retries the "bad" check should go down
        for _ in range(5):
            checks = client.get_checks()
            bad_check = next(c for c in checks if c.name == 'bad')
            if bad_check.status == pebble.CheckStatus.DOWN:
                break
            time.sleep(0.06)
        else:
            assert False, 'timed out waiting for "bad" check to go down'
        assert bad_check.failures >= 2
        assert bad_check.threshold == 2
        good_check = next(c for c in checks if c.name == 'good')
        assert good_check.status == pebble.CheckStatus.UP

        # And /v1/health should return "unhealthy" (with status HTTP 502)
        with pytest.raises(urllib.error.HTTPError) as excinfo:
            self._get_health()
        assert excinfo.value.code == 502
        health = json.loads(excinfo.value.read())
        assert health == {
            'result': {'healthy': False},
            'status': 'Bad Gateway',
            'status-code': 502,
            'type': 'sync',
        }

        # Then test filtering by check level and by name
        checks = client.get_checks(level=pebble.CheckLevel.ALIVE)
        assert len(checks) == 1
        assert checks[0].name == 'good'
        checks = client.get_checks(names=['good', 'bad'])
        assert len(checks) == 2
        assert checks[0].name == 'bad'
        assert checks[1].name == 'good'

    def _get_health(self):
        f = urllib.request.urlopen('http://localhost:4000/v1/health')
        return json.loads(f.read())

    def test_exec_wait(self, client: pebble.Client):
        process = client.exec(['true'])
        process.wait()

        excinfo: pytest.ExceptionInfo[pebble.ExecError[str]]
        with pytest.raises(pebble.ExecError) as excinfo:  # type: ignore
            process = client.exec(['/bin/sh', '-c', 'exit 42'])
            process.wait()
        assert excinfo.value.exit_code == 42

    def test_exec_wait_output(self, client: pebble.Client):
        process = client.exec(['/bin/sh', '-c', 'echo OUT; echo ERR >&2'])
        out, err = process.wait_output()
        assert out == 'OUT\n'
        assert err == 'ERR\n'

        process = client.exec(['/bin/sh', '-c', 'echo OUT; echo ERR >&2'], encoding=None)
        out, err = process.wait_output()
        assert out == b'OUT\n'
        assert err == b'ERR\n'

        excinfo: pytest.ExceptionInfo[pebble.ExecError[str]]
        with pytest.raises(pebble.ExecError) as excinfo:  # type: ignore
            process = client.exec(['/bin/sh', '-c', 'echo OUT; echo ERR >&2; exit 42'])
            process.wait_output()
        assert excinfo.value.exit_code == 42
        assert excinfo.value.stdout == 'OUT\n'
        assert excinfo.value.stderr == 'ERR\n'

    def test_exec_send_stdin(self, client: pebble.Client):
        process = client.exec(['awk', '{ print toupper($0) }'], stdin='foo\nBar\n')
        out, err = process.wait_output()
        assert out == 'FOO\nBAR\n'
        assert err == ''

        process = client.exec(
            ['awk', '{ print toupper($0) }'],
            stdin=b'foo\nBar\n',
            encoding=None,
        )
        out, err = process.wait_output()
        assert out == b'FOO\nBAR\n'
        assert err == b''

    @pytest.mark.parametrize('name', ['trailing ', 'trailing\t', 'crème'])
    def test_push_pull_name_with_whitespace_or_non_ascii(
        self, client: pebble.Client, tmp_path: pathlib.Path, name: str
    ):
        path = tmp_path / name
        content = 'foo\nbar\nbaz-42'
        client.push(path, content)
        with client.pull(path) as f:
            assert f.read() == content

    def test_push_pull(self, client: pebble.Client):
        fname = os.path.join(tempfile.gettempdir(), f'pebbletest-{uuid.uuid4()}')
        content = 'foo\nbar\nbaz-42'
        client.push(fname, content)
        with client.pull(fname) as f:
            data = f.read()
            assert data == content
        os.remove(fname)

    def test_push_pull_path(self, client: pebble.Client, tmp_path: pathlib.Path):
        path = tmp_path / f'pebbletest-{uuid.uuid4()}'
        content = 'foo\nbar\nbaz-42'
        client.push(path, content)
        with client.pull(path) as f:
            data = f.read()
            assert data == content

    @pytest.mark.parametrize(
        'name',
        [
            'back\\slash',  # \s isn't a tspecial, so this worked before the fix too.
            'back\\;slash',
            'back\\"slash',
            'back\\\\slash',
            'trailing\\',
        ],
    )
    def test_push_pull_awkward_name(
        self, client: pebble.Client, tmp_path: pathlib.Path, name: str
    ):
        path = tmp_path / name
        content = 'foo\nbar\nbaz-42'
        client.push(path, content)
        assert path.read_text() == content
        with client.pull(path) as f:
            assert f.read() == content

    @pytest.mark.parametrize('path_type', (str, pathlib.Path))
    def test_list_files_path_type(
        self,
        client: pebble.Client,
        tmp_path: pathlib.Path,
        path_type: type[str] | type[pathlib.Path],
    ):
        (foo := tmp_path / 'foo').touch()
        (bar := tmp_path / 'bar').touch()
        file_infos = client.list_files(path_type(tmp_path))
        assert {f.path for f in file_infos} == {str(foo), str(bar)}

    @pytest.mark.parametrize('path_type', (str, pathlib.Path))
    def test_make_dir_path_type(
        self,
        client: pebble.Client,
        tmp_path: pathlib.Path,
        path_type: type[str] | type[pathlib.Path],
    ):
        path = tmp_path / 'my-dir'
        assert not path.exists()
        client.make_dir(path_type(path))
        assert path.is_dir()

    @pytest.mark.parametrize('path_type', (str, pathlib.Path))
    def test_remove_path_path_type(
        self,
        client: pebble.Client,
        tmp_path: pathlib.Path,
        path_type: type[str] | type[pathlib.Path],
    ):
        path = tmp_path / 'foo'
        path.touch()
        assert path.exists()
        client.remove_path(path_type(path))
        assert not path.exists()

    def test_exec_timeout(self, client: pebble.Client):
        process = client.exec(['sleep', '0.2'], timeout=0.1)
        with pytest.raises(pebble.ChangeError) as excinfo:
            process.wait()
        assert 'timed out' in excinfo.value.err

    def test_exec_wait_timeout_reaps_io_threads(self, client: pebble.Client):
        # Regression test for canonical/operator#2556.
        #
        # Repro: the orphaned grandchild keeps the exec's stdio pipe open, so
        # the change can't finish even after Pebble kills the command at the
        # 0.1s timeout, and the wait then times out client-side.
        #
        # Before the fix, the I/O threads were left blocked on the websockets,
        # and being non-daemon they hung interpreter shutdown. This test
        # asserts that after wait_output() raises TimeoutError, the I/O
        # threads exit promptly.
        process = client.exec(['/bin/sh', '-c', 'setsid sleep 3 & sleep 3'], timeout=0.1)
        with pytest.raises(pebble.TimeoutError):
            process.wait_output()
        for thread in process._threads:
            thread.join(timeout=2)
        assert [t.name for t in process._threads if t.is_alive()] == []

    def test_exec_stdin_not_read(self, client: pebble.Client):
        # Regression test for canonical/operator#3006.
        process = client.exec(['true'], stdin=b'x' * 10_000_000, encoding=None)
        process.wait()
        assert process._stdin_thread is not None
        assert not process._stdin_thread.is_alive()

    def test_exec_stdout_writer_raises(self, client: pebble.Client):
        # Regression test for canonical/operator#3008.
        class FullDisk(io.BytesIO):
            def write(self, b: typing.Any) -> int:
                raise OSError(28, 'No space left on device')

        process = client.exec(
            ['head', '-c', '5000000', '/dev/zero'], stdout=FullDisk(), encoding=None
        )
        with pytest.raises(OSError, match='No space left on device'):
            process.wait()

    def test_exec_timeout_keeps_writer_error(self, client: pebble.Client):
        class FullDisk(io.BytesIO):
            def write(self, b: typing.Any) -> int:
                raise OSError(28, 'No space left on device')

        process = client.exec(
            ['/bin/sh', '-c', 'echo hi; exec sleep 10'],
            stdout=FullDisk(),
            encoding=None,
            timeout=1,
        )
        with pytest.raises(pebble.ChangeError) as excinfo:
            process.wait()
        assert 'timed out' in excinfo.value.err
        assert isinstance(excinfo.value.__cause__, OSError)

    def test_exec_stdin_encode_error(self, client: pebble.Client):
        # Regression test for canonical/operator#3062.
        process = client.exec(['cat'], stdin=io.StringIO('héllo'), encoding='ascii')
        with pytest.raises(UnicodeEncodeError):
            process.wait_output()

    def test_exec_stdin_read_raises(self, client: pebble.Client):
        class Closed(io.BytesIO):
            def read(self, size: int | None = -1) -> bytes:
                raise ValueError('I/O operation on closed file.')

        process = client.exec(['cat'], stdin=Closed(), encoding=None)
        with pytest.raises(ValueError, match='closed file'):
            process.wait_output()

    def test_exec_stdin_error_kills_process(self, client: pebble.Client, tmp_path: pathlib.Path):
        # The error is in the second chunk, so the command already has the first.
        ran = tmp_path / 'ran'
        process = client.exec(
            ['sh', '-c', f'cat > {tmp_path / "out"}; touch {ran}'],
            stdin=io.StringIO('x' * 20000 + 'é'),
            encoding='ascii',
        )
        with pytest.raises(UnicodeEncodeError):
            process.wait()
        assert not ran.exists()

    def test_exec_working_dir(self, client: pebble.Client):
        with tempfile.TemporaryDirectory() as temp_dir:
            process = client.exec(['pwd'], working_dir=temp_dir)
            out, err = process.wait_output()
            assert out == f'{temp_dir}\n'
            assert err == ''

    def test_exec_working_dir_path(self, client: pebble.Client, tmp_path: pathlib.Path):
        process = client.exec(['pwd'], working_dir=tmp_path)
        out, err = process.wait_output()
        assert out == f'{tmp_path}\n'
        assert err == ''

    def test_exec_environment(self, client: pebble.Client):
        process = client.exec(
            ['/bin/sh', '-c', 'echo $ONE.$TWO.$THREE'],
            environment={'ONE': '1', 'TWO': '2'},
        )
        out, err = process.wait_output()
        assert out == '1.2.\n'
        assert err == ''

    def test_exec_streaming(self, client: pebble.Client):
        process = client.exec(['cat'])
        assert process.stdout is not None

        def stdin_thread():
            assert process.stdin is not None
            try:
                for line in ['one\n', '2\n', 'THREE\n']:
                    process.stdin.write(line)
                    process.stdin.flush()
                    time.sleep(0.1)
            finally:
                process.stdin.close()

        threading.Thread(target=stdin_thread).start()

        reads: list[str] = list(process.stdout)

        process.wait()

        assert reads == ['one\n', '2\n', 'THREE\n']

    def test_exec_streaming_bytes(self, client: pebble.Client):
        process = client.exec(['cat'], encoding=None)
        assert process.stdout is not None

        def stdin_thread():
            assert process.stdin is not None
            try:
                for line in [b'one\n', b'2\n', b'THREE\n']:
                    process.stdin.write(line)
                    process.stdin.flush()
                    time.sleep(0.1)
            finally:
                process.stdin.close()

        threading.Thread(target=stdin_thread).start()

        reads: list[bytes] = list(process.stdout)

        process.wait()

        assert reads == [b'one\n', b'2\n', b'THREE\n']

    def test_log_forwarding(self, client: pebble.Client):
        client.add_layer(
            'log-forwarder',
            {
                'services': {
                    'tired': {
                        'override': 'replace',
                        'command': 'sleep 1',
                    },
                },
                'log-targets': {
                    'pretend-loki': {
                        'type': 'loki',
                        'override': 'replace',
                        'location': 'https://example.com',
                        'services': ['all'],
                        'labels': {'foo': 'bar'},
                    },
                },
            },
            combine=True,
        )
        plan = client.get_plan()
        assert len(plan.log_targets) == 1
        assert plan.log_targets['pretend-loki'].type == 'loki'
        assert plan.log_targets['pretend-loki'].override == 'replace'
        assert plan.log_targets['pretend-loki'].location == 'https://example.com'
        assert plan.log_targets['pretend-loki'].services == ['all']
        assert plan.log_targets['pretend-loki'].labels == {'foo': 'bar'}

    def test_identities(self, client: pebble.Client):
        identities = client.get_identities()
        assert len(identities) == 0

        identities = {
            'web': pebble.Identity.from_dict({
                'access': 'metrics',
                'basic': {
                    'password': '$6$et3kBQywmQQ./htQ$MuUHB8DyxOzZT//NXas0aT.P0j0DJA8fCWvpOJ9kn9O0HIlAvEcAJVGQ6OVr23ndtK9kiNgCnMs2NJtDe/nhC1'  # ruff: ignore[line-too-long]
                },
            }),
            'alice': pebble.Identity.from_dict({
                'access': 'admin',
                'local': {'user-id': 42},
            }),
        }
        client.replace_identities(identities)
        identities = client.get_identities()
        assert len(identities) == 2
        assert identities['web'].access == pebble.IdentityAccess.METRICS
        assert identities['web'].basic is not None
        assert identities['web'].basic.password == '*****'
        assert identities['alice'].access == pebble.IdentityAccess.ADMIN
        assert identities['alice'].local is not None
        assert identities['alice'].local.user_id == 42

        identities['alice'].local.user_id = 1000
        client.replace_identities(identities)
        identities = client.get_identities()
        assert identities['alice'].local is not None
        assert identities['alice'].local.user_id == 1000

        client.remove_identities({'web', 'alice'})
        identities = client.get_identities()
        assert len(identities) == 0

    def test_temp_files_cleaned_up_on_failed_pull(
        self,
        tmp_path: pathlib.Path,
        client: pebble.Client,
        monkeypatch: pytest.MonkeyPatch,
    ):
        client.push(f'{tmp_path}/test', os.urandom(1024 * 1024))  # chunk size is 16 * 2014
        tf = tempfile.NamedTemporaryFile(delete=False)  # ruff: ignore[open-file-with-context-handler]
        # Patch get_response to force a ProtocolError exception.
        monkeypatch.setattr(pebble._FilesParser, 'get_response', lambda self: None)  # type: ignore
        # Use our previously created temp dir so we can verify that it gets cleaned up.
        monkeypatch.setattr(tempfile, 'NamedTemporaryFile', lambda *args, **kwargs: tf)  # type: ignore
        with pytest.raises(pebble.ProtocolError):
            client.pull(f'{tmp_path}/test')
        assert not pathlib.Path(tf.name).exists()


@pytest.mark.skipif(
    os.getenv('RUN_REAL_PEBBLE_TESTS') != '1',
    reason='RUN_REAL_PEBBLE_TESTS not set',
)
class TestPebbleStorageAPIsUsingRealPebble(PebbleStorageAPIsTestMixin):
    @pytest.fixture
    def pebble_dir(self):
        pebble_path = os.getenv('PEBBLE')
        assert pebble_path is not None
        pebble_dir = tempfile.mkdtemp(dir=pebble_path)
        yield pebble_dir
        shutil.rmtree(pebble_dir)


@pytest.mark.skipif(
    os.getenv('RUN_REAL_PEBBLE_TESTS') != '1',
    reason='RUN_REAL_PEBBLE_TESTS not set',
)
class TestNoticesUsingRealPebble(PebbleNoticesMixin):
    pass


# The comparison below runs each case against a real Pebble and against
# ops.testing's Pebble client, and compares what happened. A case takes a
# client and returns what its last call returned.
_PebbleCase = Callable[[pebble.Client], object]

_SLEEP = 'sleep 1000'


def _add_services(client: pebble.Client, startup: str = 'disabled') -> None:
    """Add services a, b and c, where a requires b."""
    client.add_layer(
        'base',
        {
            'services': {
                'a': {
                    'override': 'replace',
                    'command': _SLEEP,
                    'startup': startup,
                    'requires': ['b'],
                },
                'b': {'override': 'replace', 'command': _SLEEP, 'startup': startup},
                'c': {'override': 'replace', 'command': _SLEEP, 'startup': startup},
            }
        },
    )


def _add_ordered_services(client: pebble.Client) -> None:
    """Add services a to e, where a starts after d, and b before e."""
    client.add_layer(
        'base',
        {
            'services': {
                'a': {'override': 'replace', 'command': _SLEEP, 'after': ['d']},
                'b': {'override': 'replace', 'command': _SLEEP, 'before': ['e']},
                'c': {'override': 'replace', 'command': _SLEEP},
                'd': {'override': 'replace', 'command': _SLEEP},
                'e': {'override': 'replace', 'command': _SLEEP},
            }
        },
    )


# A disabled check, a running one, and one with a threshold of 0. This is YAML
# rather than a dict, because the client drops a threshold of 0 from a dict
# layer, so the 0 would never reach Pebble ('off' is quoted because PyYAML
# reads it as false). The period is in Pebble's own format, because
# ops.testing returns the layers as they were added, without normalising them.
# The checks are in name order, which is the order Pebble returns them in, so
# that the checks-*-order cases are the only ones that compare the order.
_CHECKS_LAYER = """
checks:
  'off':
    override: replace
    period: 1h0m0s
    startup: disabled
    exec: {command: 'true'}
  up:
    override: replace
    period: 1h0m0s
    exec: {command: 'true'}
  zero:
    override: replace
    period: 1h0m0s
    threshold: 0
    exec: {command: 'true'}
"""


def _add_checks(client: pebble.Client) -> None:
    client.add_layer('base', _CHECKS_LAYER)


def _add_levelled_checks(client: pebble.Client) -> None:
    """Add an alive check, a ready check, and a check without a level."""
    client.add_layer(
        'base',
        """
checks:
  alive:
    override: replace
    period: 1h0m0s
    level: alive
    exec: {command: 'true'}
  ready:
    override: replace
    period: 1h0m0s
    level: ready
    exec: {command: 'true'}
  unset:
    override: replace
    period: 1h0m0s
    exec: {command: 'true'}
""",
    )


def _steps(*steps: _PebbleCase) -> _PebbleCase:
    def run(client: pebble.Client) -> object:
        result = None
        for step in steps:
            result = step(client)
        return result

    return run


def _discard_result(call: _PebbleCase) -> _PebbleCase:
    def run(client: pebble.Client) -> None:
        call(client)

    return run


def _error_name(case: _PebbleCase, client: pebble.Client) -> str | None:
    try:
        case(client)
    except Exception as error:
        return type(error).__name__
    return None


def _error_class(call: _PebbleCase) -> _PebbleCase:
    """Return the class of the error the call raises, without the code and message."""
    return functools.partial(_error_name, call)


_PEBBLE_CASES: dict[str, _PebbleCase] = {
    # Layers and the plan.
    'layer-add': _add_services,
    'layer-second-layer-merges-into-a-service': _steps(
        _add_services,
        lambda c: c.add_layer(
            'more', {'services': {'a': {'override': 'merge', 'environment': {'X': '1'}}}}
        ),
    ),
    'layer-same-label-with-combine': _steps(
        _add_services,
        lambda c: c.add_layer(
            'base',
            {'services': {'a': {'override': 'merge', 'environment': {'X': '1'}}}},
            combine=True,
        ),
    ),
    'layer-same-label-without-combine': _steps(_add_services, _add_services),
    'layer-service-without-override': lambda c: c.add_layer(
        'l', {'services': {'s': {'command': _SLEEP}}}
    ),
    'layer-check-without-override': lambda c: c.add_layer(
        'l', {'checks': {'k': {'exec': {'command': 'true'}}}}
    ),
    'layer-log-target-without-override': lambda c: c.add_layer(
        'l', {'log-targets': {'t': {'type': 'loki', 'location': 'http://localhost:3100'}}}
    ),
    'layer-invalid-override': lambda c: c.add_layer(
        'l', {'services': {'s': {'override': 'bogus', 'command': _SLEEP}}}
    ),
    'layer-service-without-command': lambda c: c.add_layer(
        'l', {'services': {'s': {'override': 'replace', 'startup': 'enabled'}}}
    ),
    'layer-merge-into-a-service-that-does-not-exist': lambda c: c.add_layer(
        'l',
        {'services': {'s': {'override': 'merge', 'command': _SLEEP, 'environment': {'X': '1'}}}},
    ),
    'layer-service-requires-a-service-that-does-not-exist': lambda c: c.add_layer(
        'l', {'services': {'s': {'override': 'replace', 'command': _SLEEP, 'requires': ['x']}}}
    ),
    'layer-check-without-http-tcp-or-exec': lambda c: c.add_layer(
        'l', {'checks': {'k': {'override': 'replace', 'period': '1h0m0s'}}}
    ),
    'layer-check-with-threshold-0': _add_checks,
    'layer-durations': lambda c: c.add_layer(
        'l',
        {
            'services': {'s': {'override': 'replace', 'command': _SLEEP, 'kill-delay': '90s'}},
            'checks': {'k': {'override': 'replace', 'period': '1h', 'exec': {'command': 'true'}}},
        },
    ),
    # Services.
    'services-start-a-which-requires-b': _steps(_add_services, lambda c: c.start_services(['a'])),
    'services-stop-b-which-a-requires': _steps(
        _add_services,
        lambda c: c.start_services(['a', 'b']),
        lambda c: c.stop_services(['b']),
    ),
    'services-replan-starts-what-an-enabled-service-requires': _steps(
        lambda c: c.add_layer(
            'base',
            {
                'services': {
                    'a': {
                        'override': 'replace',
                        'command': _SLEEP,
                        'startup': 'enabled',
                        'requires': ['b'],
                    },
                    'b': {'override': 'replace', 'command': _SLEEP},
                }
            },
        ),
        _discard_result(lambda c: c.replan_services()),
    ),
    'services-start-an-active-service': _steps(
        _add_services, lambda c: c.start_services(['c']), lambda c: c.start_services(['c'])
    ),
    'services-stop-a-running-service': _steps(
        _add_services, lambda c: c.start_services(['c']), lambda c: c.stop_services(['c'])
    ),
    'services-stop-an-inactive-service': _steps(_add_services, lambda c: c.stop_services(['c'])),
    'services-stop-in-dependency-order': _steps(
        _add_ordered_services,
        lambda c: [
            task.summary for task in c.get_change(c.stop_services(['e', 'd', 'c', 'b', 'a'])).tasks
        ],
    ),
    'services-restart-a-running-service': _steps(
        _add_services, lambda c: c.start_services(['c']), lambda c: c.restart_services(['c'])
    ),
    'services-restart-an-inactive-service': _steps(
        _add_services, lambda c: c.restart_services(['c'])
    ),
    'services-start-no-services': _steps(_add_services, lambda c: c.start_services([])),
    'services-stop-no-services': _steps(_add_services, lambda c: c.stop_services([])),
    'services-restart-no-services': _steps(_add_services, lambda c: c.restart_services([])),
    'services-start-an-unknown-service': _steps(_add_services, lambda c: c.start_services(['x'])),
    'services-start-a-known-and-an-unknown-service': _steps(
        _add_services, _error_class(lambda c: c.start_services(['c', 'x']))
    ),
    'services-stop-an-unknown-service': _steps(_add_services, lambda c: c.stop_services(['x'])),
    'services-replan': _steps(
        lambda c: _add_services(c, startup='enabled'),
        _discard_result(lambda c: c.replan_services()),
    ),
    'services-replan-result': lambda c: c.replan_services(),
    'services-autostart': _steps(
        lambda c: _add_services(c, startup='enabled'),
        _discard_result(lambda c: c.autostart_services()),
    ),
    'services-autostart-result': _steps(
        lambda c: c.add_layer(
            'l',
            {'services': {'s': {'override': 'replace', 'command': _SLEEP, 'startup': 'enabled'}}},
        ),
        lambda c: c.autostart_services(),
    ),
    'services-autostart-with-every-service-disabled': _steps(
        _add_services, lambda c: c.autostart_services()
    ),
    'services-get-by-name': _steps(_add_services, lambda c: c.get_services(['a', 'x'])),
    'services-get-with-empty-names': _steps(_add_services, lambda c: c.get_services([])),
    'services-signal-an-inactive-service': _steps(
        _add_services, lambda c: c.send_signal('SIGHUP', ['c'])
    ),
    'services-signal-an-unknown-service': _steps(
        _add_services, lambda c: c.send_signal('SIGHUP', ['x'])
    ),
    'services-signal-no-services': _steps(_add_services, lambda c: c.send_signal('SIGHUP', [])),
    # Checks.
    'checks-get': _steps(_add_checks, lambda c: c.get_checks()),
    'checks-get-startup': _steps(
        _add_checks, lambda c: {info.name: info.startup for info in c.get_checks()}
    ),
    'checks-get-successes': _steps(
        _add_checks, lambda c: {info.name: info.successes for info in c.get_checks()}
    ),
    'checks-get-change-id': _steps(
        _add_checks, lambda c: {info.name: info.change_id is None for info in c.get_checks()}
    ),
    'checks-get-by-name': _steps(
        _add_checks, lambda c: [info.name for info in c.get_checks(names=['up', 'x'])]
    ),
    'checks-get-with-empty-names': _steps(
        _add_checks, lambda c: [info.name for info in c.get_checks(names=[])]
    ),
    'checks-get-alive': _steps(
        _add_levelled_checks,
        lambda c: [info.name for info in c.get_checks(level=pebble.CheckLevel.ALIVE)],
    ),
    'checks-get-ready': _steps(
        _add_levelled_checks,
        lambda c: [info.name for info in c.get_checks(level=pebble.CheckLevel.READY)],
    ),
    'checks-get-order': _steps(
        lambda c: c.add_layer(
            'l',
            {
                'checks': {
                    'b': {'override': 'replace', 'period': '1h0m0s', 'exec': {'command': 'true'}},
                    'a': {'override': 'replace', 'period': '1h0m0s', 'exec': {'command': 'true'}},
                }
            },
        ),
        lambda c: [info.name for info in c.get_checks()],
    ),
    'checks-start-order': _steps(
        _add_checks,
        lambda c: c.stop_checks(['up', 'zero']),
        lambda c: c.start_checks(['zero', 'up']),
    ),
    'checks-stop-order': _steps(_add_checks, lambda c: c.stop_checks(['zero', 'up'])),
    'checks-start-a-disabled-check': _steps(_add_checks, lambda c: c.start_checks(['off'])),
    'checks-start-a-running-check': _steps(_add_checks, lambda c: c.start_checks(['up'])),
    'checks-stop-a-running-check': _steps(_add_checks, lambda c: c.stop_checks(['up'])),
    'checks-stop-a-stopped-check': _steps(_add_checks, lambda c: c.stop_checks(['off'])),
    'checks-start-an-unknown-check': _steps(_add_checks, lambda c: c.start_checks(['x'])),
    'checks-start-a-known-and-an-unknown-check': _steps(
        _add_checks, _error_class(lambda c: c.start_checks(['off', 'x']))
    ),
    'checks-stop-an-unknown-check': _steps(_add_checks, lambda c: c.stop_checks(['x'])),
    'checks-stop-a-known-and-an-unknown-check': _steps(
        _add_checks, _error_class(lambda c: c.stop_checks(['up', 'x']))
    ),
    'checks-start-no-checks': _steps(_add_checks, lambda c: c.start_checks([])),
    'checks-stop-no-checks': _steps(_add_checks, lambda c: c.stop_checks([])),
}

# What each known difference is. A case that differs is marked
# xfail(strict=True) with one of these, so the PR that fixes a difference
# has to remove its cases from _PEBBLE_XFAILS. Each difference has cases of
# its own, and the other cases leave it out (with _discard_result,
# _error_class, or by returning only what they're about), so that an xfail
# doesn't hide anything else in its case.
_PLAN_NOT_VALIDATED = 'the combined plan is not validated when a layer is added'
_DURATIONS = "the plan has durations as they were added, rather than in Pebble's format"
_REQUIRES = 'starting and stopping services does not follow requires'
_SERVICE_ERRORS = 'an unknown service name is not quoted in the error message'
_REPLAN_RESULT = 'replan_services and autostart_services return None rather than a change ID'
_NO_DEFAULT_SERVICES = "autostart_services with no enabled services returns None, not Pebble's 400"
_SIGNAL_NO_SERVICES = "send_signal with no service names raises TypeError, not Pebble's 400"
_CHECK_ORDER = 'checks are returned in layer or request order rather than by name'
_CHECK_STARTUP = "a check's info has startup unset rather than enabled"
_CHECK_SUCCESSES = "a check's info has successes None rather than 0"
_CHECK_CHANGE_ID = "a check without a change has a change_id of ChangeID('') rather than None"
_CHECK_NAME_ERRORS = "an unknown check name is a 404 with its own message, not Pebble's 400"
_CHECK_NAMES_NOT_ATOMIC = (
    'start_checks and stop_checks change the known checks before failing on an unknown one'
)
_EMPTY_CHECK_NAMES = 'start_checks and stop_checks accept an empty list of names'
_NO_CONNECTION = 'does not check the connection'

_PEBBLE_XFAILS = {
    'layer-service-without-command': _PLAN_NOT_VALIDATED,
    'layer-service-requires-a-service-that-does-not-exist': _PLAN_NOT_VALIDATED,
    'layer-check-without-http-tcp-or-exec': _PLAN_NOT_VALIDATED,
    'layer-durations': _DURATIONS,
    'services-start-a-which-requires-b': _REQUIRES,
    'services-stop-b-which-a-requires': _REQUIRES,
    'services-replan-starts-what-an-enabled-service-requires': _REQUIRES,
    'services-start-an-unknown-service': _SERVICE_ERRORS,
    'services-stop-an-unknown-service': _SERVICE_ERRORS,
    'services-replan-result': _REPLAN_RESULT,
    'services-autostart-with-every-service-disabled': _NO_DEFAULT_SERVICES,
    'services-signal-no-services': _SIGNAL_NO_SERVICES,
    'services-autostart-result': _REPLAN_RESULT,
    'checks-get-order': _CHECK_ORDER,
    'checks-start-order': _CHECK_ORDER,
    'checks-stop-order': _CHECK_ORDER,
    'checks-get-startup': _CHECK_STARTUP,
    'checks-get-successes': _CHECK_SUCCESSES,
    'checks-get-change-id': _CHECK_CHANGE_ID,
    'checks-start-an-unknown-check': _CHECK_NAME_ERRORS,
    'checks-start-a-known-and-an-unknown-check': _CHECK_NAMES_NOT_ATOMIC,
    'checks-stop-an-unknown-check': _CHECK_NAME_ERRORS,
    'checks-stop-a-known-and-an-unknown-check': _CHECK_NAMES_NOT_ATOMIC,
    'checks-start-no-checks': _EMPTY_CHECK_NAMES,
    'checks-stop-no-checks': _EMPTY_CHECK_NAMES,
}


def _pebble_case_params(cases: dict[str, _PebbleCase], xfails: dict[str, str]):
    params: list[object] = []
    for name, case in cases.items():
        reason = xfails.get(name)
        if reason is None:
            params.append(pytest.param(case, id=name))
        else:
            mark = pytest.mark.xfail(strict=True, raises=AssertionError, reason=reason)
            params.append(pytest.param(case, id=name, marks=mark))
    return params


def _enum_value(value: object) -> object:
    return getattr(value, 'value', value)


def _comparable(value: object) -> object:
    """Turn what a call returned into something to compare across the two clients."""
    if isinstance(value, pebble.ChangeID):
        # Pebble numbers its changes, and ops.testing uses UUIDs.
        return 'ChangeID'
    if isinstance(value, pebble.ServiceInfo):
        return ('service', value.name, _enum_value(value.startup), _enum_value(value.current))
    if isinstance(value, pebble.CheckInfo):
        # The startup and successes fields are compared by their own cases, and
        # so is whether change_id is None or ChangeID('').
        return (
            'check',
            value.name,
            _enum_value(value.level),
            _enum_value(value.status),
            value.failures,
            value.threshold,
            bool(value.change_id),
        )
    if isinstance(value, list):
        items = typing.cast('list[object]', value)
        return [_comparable(item) for item in items]
    return value


def _pebble_state(client: pebble.Client) -> tuple[object, ...]:
    plan = client.get_plan().to_dict()
    # Pebble fills in a check's default threshold in the plan. ops.testing
    # deliberately returns the plan without it, so that charm tests can
    # compare the plan with their own layers (see #2923).
    for check in plan.get('checks', {}).values():
        check.pop('threshold', None)
    services = [
        (info.name, _enum_value(info.startup), _enum_value(info.current))
        for info in client.get_services()
    ]
    # The startup and successes fields, and whether change_id is None or
    # ChangeID(''), are compared by the checks-get-startup, checks-get-successes
    # and checks-get-change-id cases only, so that their differences don't hide
    # the others.
    checks = [
        (
            info.name,
            _enum_value(info.level),
            _enum_value(info.status),
            info.failures,
            info.threshold,
            bool(info.change_id),
        )
        for info in client.get_checks()
    ]
    return plan, services, checks


def _pebble_outcome(case: _PebbleCase, client: pebble.Client) -> tuple[object, ...]:
    # The state afterwards is part of the outcome, so a case also fails if a
    # call that raised changed something first.
    try:
        result = case(client)
    except pebble.APIError as error:
        return ('APIError', error.code, error.message, _pebble_state(client))
    except Exception as error:
        # ops.testing raises its layer errors as RuntimeError('400 Bad Request:
        # ...') rather than APIError, and that's staying (see #2923), so compare
        # them as Pebble's 400.
        prefix = '400 Bad Request: '
        if isinstance(error, RuntimeError) and str(error).startswith(prefix):
            return ('APIError', 400, str(error).removeprefix(prefix), _pebble_state(client))
        return (type(error).__name__, str(error), _pebble_state(client))
    return ('ok', _comparable(result), _pebble_state(client))


@contextlib.contextmanager
def _testing_pebble_client(*, can_connect: bool = True) -> Generator[pebble.Client]:
    """Yield ops.testing's Pebble client, as a charm's container gets it."""
    ctx = ops.testing.Context(ops.CharmBase, meta={'name': 'charm', 'containers': {'c': {}}})
    state = ops.testing.State(
        containers={ops.testing.Container(name='c', can_connect=can_connect)}
    )
    with ctx(ctx.on.start(), state=state) as mgr:
        mgr.run()
        yield mgr.charm.unit.get_container('c').pebble


@pytest.fixture
def fresh_pebble() -> Generator[pebble.Client]:
    """Start a Pebble of its own for the test, so that its plan starts empty.

    The Pebble that `tox -e pebble` starts keeps every layer that earlier
    tests added, and there's no way to remove a layer.
    """
    # pytest.fail rather than assert, because the xfail(raises=AssertionError)
    # marks would also catch an AssertionError from this fixture.
    pebble_bin = shutil.which('pebble')
    if pebble_bin is None:
        pytest.fail('pebble must be on the PATH')
    with tempfile.TemporaryDirectory() as pebble_dir:
        socket_path = os.path.join(pebble_dir, '.pebble.socket')
        # PEBBLE_SOCKET would move the socket, and PEBBLE_COPY_ONCE would seed
        # the plan, so neither is passed through from the environment.
        env = {**os.environ, 'PEBBLE': pebble_dir, 'PEBBLE_SOCKET': socket_path}
        env.pop('PEBBLE_COPY_ONCE', None)
        log_path = os.path.join(pebble_dir, 'pebble.log')
        with open(log_path, 'wb') as log:
            process = subprocess.Popen(
                [pebble_bin, 'run', '--create-dirs'],
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
            )
        try:
            client = pebble.Client(socket_path=socket_path)
            deadline = time.monotonic() + 30
            while True:
                try:
                    client.get_system_info()
                    break
                except pebble.ConnectionError:
                    if process.poll() is not None:
                        output = pathlib.Path(log_path).read_text(errors='replace')
                        pytest.fail(f'pebble run exited with {process.returncode}:\n{output}')
                    if time.monotonic() > deadline:
                        output = pathlib.Path(log_path).read_text(errors='replace')
                        pytest.fail(f'pebble run did not start in 30 seconds:\n{output}')
                    time.sleep(0.05)
            yield client
        finally:
            # Pebble stops the services it started before it exits.
            process.terminate()
            try:
                process.wait(timeout=60)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
                raise


# Each call a charm can make, for the comparison without a connection. The
# testing client doesn't implement warnings, changes (other than
# get_change), or identities, so those calls are left out.
_NO_CONNECTION_CALLS: dict[str, _PebbleCase] = {
    'get_system_info': lambda c: c.get_system_info(),
    'get_change': lambda c: c.get_change(pebble.ChangeID('1')),
    'autostart_services': lambda c: c.autostart_services(),
    'replan_services': lambda c: c.replan_services(),
    'start_services': lambda c: c.start_services(['s']),
    'stop_services': lambda c: c.stop_services(['s']),
    'restart_services': lambda c: c.restart_services(['s']),
    'add_layer': _add_services,
    'get_plan': lambda c: c.get_plan(),
    'get_services': lambda c: c.get_services(),
    'pull': lambda c: c.pull('/x'),
    'push': lambda c: c.push('/x', 'y'),
    'list_files': lambda c: c.list_files('/'),
    'make_dir': lambda c: c.make_dir('/d'),
    'remove_path': lambda c: c.remove_path('/x'),
    'exec': lambda c: c.exec(['true']),
    'send_signal': lambda c: c.send_signal('SIGHUP', ['s']),
    'get_checks': lambda c: c.get_checks(),
    'start_checks': lambda c: c.start_checks(['k']),
    'stop_checks': lambda c: c.stop_checks(['k']),
    'notify': lambda c: c.notify(pebble.NoticeType.CUSTOM, 'example.com/x'),
    'get_notice': lambda c: c.get_notice('1'),
    'get_notices': lambda c: c.get_notices(),
}

_NO_CONNECTION_XFAILS = {
    'get_checks': _NO_CONNECTION,
    'notify': _NO_CONNECTION,
    'get_notice': _NO_CONNECTION,
    'get_notices': _NO_CONNECTION,
}


@pytest.mark.skipif(
    os.getenv('RUN_REAL_PEBBLE_TESTS') != '1',
    reason='RUN_REAL_PEBBLE_TESTS not set',
)
class TestMockPebbleMatchesRealPebble:
    """Compare ops.testing's Pebble client with real Pebble, call by call.

    Each case makes the same calls against a real Pebble with an empty plan
    and against the client behind an ops.testing container, and compares the
    outcome: what the last call returned, or the error it raised (the class,
    and for an APIError the code and message), and then the plan, the
    services and the checks. Real Pebble is the reference, so a new
    difference fails without anyone having to anticipate it.

    Files and notices are left to their own tests. Cases that currently
    differ are marked xfail(strict=True) with the difference.
    """

    @pytest.mark.parametrize('case', _pebble_case_params(_PEBBLE_CASES, _PEBBLE_XFAILS))
    def test_case(self, fresh_pebble: pebble.Client, case: _PebbleCase):
        real = _pebble_outcome(case, fresh_pebble)
        with _testing_pebble_client() as testing_client:
            mock = _pebble_outcome(case, testing_client)
        assert mock == real

    @pytest.mark.parametrize(
        'call', _pebble_case_params(_NO_CONNECTION_CALLS, _NO_CONNECTION_XFAILS)
    )
    def test_without_connection(self, call: _PebbleCase):
        # A client for a Pebble that isn't running is what a charm has
        # before its workload container is ready.
        with tempfile.TemporaryDirectory() as pebble_dir:
            socket_path = os.path.join(pebble_dir, '.pebble.socket')
            real = _error_name(call, pebble.Client(socket_path=socket_path))
        with _testing_pebble_client(can_connect=False) as testing_client:
            mock = _error_name(call, testing_client)
        if real != 'ConnectionError':
            pytest.fail(f'expected ConnectionError from a Pebble that is not running, got {real}')
        assert mock == real

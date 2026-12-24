# Copyright 2023 Canonical Ltd.
# See LICENSE file for licensing details.

from __future__ import annotations

import dataclasses
import datetime
import io
import pathlib
import re
from typing import TYPE_CHECKING

import pytest
from scenario import Context
from scenario.errors import StateValidationError, UncaughtCharmError
from scenario.state import (
    CheckInfo,
    Container,
    Exec,
    Mount,
    Notice,
    ServiceBehaviour,
    ServiceFailureMode,
    ServiceStart,
    State,
)

import ops
from ops import CharmBase, Framework, pebble
from ops.log import _get_juju_log_and_app_id

from ..helpers import state_delta, trigger

if TYPE_CHECKING:
    from ops.pebble import LayerDict, ServiceDict


class Charm(ops.CharmBase):
    def __init__(self, framework: ops.Framework):
        super().__init__(framework)
        for evt in self.on.events().values():
            framework.observe(evt, self._on_event)

    def _on_event(self, event: ops.EventBase):
        pass


def test_no_containers():
    def callback(self: ops.CharmBase):
        assert not self.unit.containers

    trigger(
        State(),
        charm_type=Charm,
        meta={'name': 'foo'},
        event='start',
        post_event=callback,
    )


def test_containers_from_meta():
    def callback(self: ops.CharmBase):
        assert self.unit.containers
        assert self.unit.get_container('foo')

    trigger(
        State(),
        charm_type=Charm,
        meta={'name': 'foo', 'containers': {'foo': {}}},
        event='start',
        post_event=callback,
    )


@pytest.mark.parametrize('can_connect', (True, False))
def test_connectivity(can_connect: bool):
    def callback(self: ops.CharmBase):
        assert can_connect == self.unit.get_container('foo').can_connect()

    trigger(
        State(containers={Container(name='foo', can_connect=can_connect)}),
        charm_type=Charm,
        meta={'name': 'foo', 'containers': {'foo': {}}},
        event='start',
        post_event=callback,
    )


def test_fs_push(tmp_path: pathlib.Path):
    text = 'lorem ipsum/n alles amat gloriae foo'

    pth = tmp_path / 'textfile'
    pth.write_text(text)

    def callback(self: ops.CharmBase):
        container = self.unit.get_container('foo')
        with container.pull('/bar/baz.txt') as baz:
            assert baz.read() == text

    trigger(
        State(
            containers={
                Container(
                    name='foo',
                    can_connect=True,
                    mounts={'bar': Mount(location='/bar/baz.txt', source=pth)},
                )
            }
        ),
        charm_type=Charm,
        meta={'name': 'foo', 'containers': {'foo': {}}},
        event='start',
        post_event=callback,
    )


@pytest.mark.parametrize('make_dirs', (True, False))
def test_fs_pull(tmp_path: pathlib.Path, make_dirs: bool):
    text = 'lorem ipsum/n alles amat gloriae foo'

    def callback(self: ops.CharmBase):
        container = self.unit.get_container('foo')
        if make_dirs:
            container.push('/foo/bar/baz.txt', text, make_dirs=make_dirs)
            # check that pulling immediately 'works'
            with container.pull('/foo/bar/baz.txt') as baz:
                assert baz.read() == text
        else:
            with pytest.raises(ops.pebble.PathError):
                container.push('/foo/bar/baz.txt', text, make_dirs=make_dirs)

            # check that nothing was changed
            with pytest.raises((FileNotFoundError, ops.pebble.PathError)):
                container.pull('/foo/bar/baz.txt')

    container = Container(
        name='foo',
        can_connect=True,
        mounts={'foo': Mount(location='/foo', source=tmp_path)},
    )
    state = State(containers={container})

    ctx = Context(
        charm_type=Charm,
        meta={'name': 'foo', 'containers': {'foo': {}}},
    )
    with ctx(ctx.on.start(), state=state) as mgr:
        out = mgr.run()
        callback(mgr.charm)

    if make_dirs:
        # this is one way to retrieve the file
        file = tmp_path / 'bar' / 'baz.txt'

        # another is:
        base = pathlib.Path(out.get_container('foo').mounts['foo'].source)
        assert file == base / 'bar' / 'baz.txt'

        # but that is actually a symlink to the context's root tmp folder:
        base = ctx._tmp_path
        assert (base / 'containers' / 'foo' / 'foo' / 'bar' / 'baz.txt').read_text() == text
        assert file.read_text() == text

        # shortcut for API niceness purposes:
        file = container.get_filesystem(ctx) / 'foo' / 'bar' / 'baz.txt'
        assert file.read_text() == text

    else:
        # nothing has changed
        out_purged = dataclasses.replace(out, stored_states=state.stored_states)
        assert not state_delta(out_purged, state)


LS = """
.rw-rw-r--  228 ubuntu ubuntu 18 jan 12:05 -- charmcraft.yaml
.rw-rw-r--  497 ubuntu ubuntu 18 jan 12:05 -- config.yaml
.rw-rw-r--  900 ubuntu ubuntu 18 jan 12:05 -- CONTRIBUTING.md
drwxrwxr-x    - ubuntu ubuntu 18 jan 12:06 -- lib
.rw-rw-r--  11k ubuntu ubuntu 18 jan 12:05 -- LICENSE
.rw-rw-r-- 1,6k ubuntu ubuntu 18 jan 12:05 -- metadata.yaml
.rw-rw-r--  845 ubuntu ubuntu 18 jan 12:05 -- pyproject.toml
.rw-rw-r--  831 ubuntu ubuntu 18 jan 12:05 -- README.md
.rw-rw-r--   13 ubuntu ubuntu 18 jan 12:05 -- requirements.txt
drwxrwxr-x    - ubuntu ubuntu 18 jan 12:05 -- src
drwxrwxr-x    - ubuntu ubuntu 18 jan 12:05 -- tests
.rw-rw-r-- 1,9k ubuntu ubuntu 18 jan 12:05 -- tox.ini
"""
PS = """
    PID TTY          TIME CMD
 298238 pts/3    00:00:04 zsh
1992454 pts/3    00:00:00 ps
"""


@pytest.mark.parametrize(
    'cmd, out',
    (
        ('ls', LS),
        ('ps', PS),
    ),
)
def test_exec(cmd: str, out: str):
    def callback(self: ops.CharmBase):
        container = self.unit.get_container('foo')
        proc = container.exec([cmd])
        proc.wait()
        assert proc.stdout is not None
        assert proc.stdout.read() == out

    trigger(
        State(
            containers={
                Container(
                    name='foo',
                    can_connect=True,
                    execs={Exec([cmd], stdout=out)},
                )
            }
        ),
        charm_type=Charm,
        meta={'name': 'foo', 'containers': {'foo': {}}},
        event='start',
        post_event=callback,
    )


class ExecCharm(ops.CharmBase):
    stdin: str | io.StringIO | None
    write: str | None

    def __init__(self, framework: ops.Framework):
        super().__init__(framework)
        self.framework.observe(self.on.foo_pebble_ready, self._on_ready)

    def _on_ready(self, _: ops.EventBase):
        proc = self.unit.get_container('foo').exec(['ls'], stdin=self.stdin)
        if self.write:
            assert proc.stdin is not None
            proc.stdin.write(self.write)
        proc.wait()


@pytest.mark.parametrize(
    'stdin,write',
    (
        [None, 'hello world!'],
        ['hello world!', None],
        [io.StringIO('hello world!'), None],
    ),
)
def test_exec_history_stdin(
    monkeypatch: pytest.MonkeyPatch, stdin: str | io.StringIO | None, write: str | None
):
    monkeypatch.setattr(ExecCharm, 'stdin', stdin, raising=False)
    monkeypatch.setattr(ExecCharm, 'write', write, raising=False)
    ctx = Context(ExecCharm, meta={'name': 'foo', 'containers': {'foo': {}}})
    container = Container(name='foo', can_connect=True, execs={Exec([])})
    ctx.run(ctx.on.pebble_ready(container=container), State(containers={container}))
    assert ctx.exec_history[container.name][0].stdin == 'hello world!'


def test_pebble_ready():
    def callback(self: ops.CharmBase):
        foo = self.unit.get_container('foo')
        assert foo.can_connect()

    container = Container(name='foo', can_connect=True)

    trigger(
        State(containers={container}),
        charm_type=Charm,
        meta={'name': 'foo', 'containers': {'foo': {}}},
        event='pebble_ready',
        post_event=callback,
    )


class PlanCharm(ops.CharmBase):
    starting_service_status: ops.pebble.ServiceStatus

    def __init__(self, framework: ops.Framework):
        super().__init__(framework)
        framework.observe(self.on.foo_pebble_ready, self._on_ready)

    def _on_ready(self, event: ops.PebbleReadyEvent):
        foo = event.workload

        assert foo.get_plan().to_dict() == {'services': {'fooserv': {'startup': 'enabled'}}}
        fooserv = foo.get_services('fooserv')['fooserv']
        assert fooserv.startup == ops.pebble.ServiceStartup.ENABLED
        assert fooserv.current == ops.pebble.ServiceStatus.ACTIVE

        foo.add_layer(
            'bar',
            {
                'summary': 'bla',
                'description': 'deadbeef',
                'services': {'barserv': {'override': 'replace', 'startup': 'disabled'}},
            },
        )

        foo.replan()
        assert foo.get_plan().to_dict() == {
            'services': {
                'barserv': {'override': 'replace', 'startup': 'disabled'},
                'fooserv': {'startup': 'enabled'},
            }
        }

        assert foo.get_service('barserv').current == self.starting_service_status
        foo.start('barserv')
        # whatever the original state, starting a service sets it to active
        assert foo.get_service('barserv').current == ops.pebble.ServiceStatus.ACTIVE


@pytest.mark.parametrize('starting_service_status', ops.pebble.ServiceStatus)
def test_pebble_plan(
    monkeypatch: pytest.MonkeyPatch, starting_service_status: ops.pebble.ServiceStatus
):
    monkeypatch.setattr(
        PlanCharm, 'starting_service_status', starting_service_status, raising=False
    )

    container = Container(
        name='foo',
        can_connect=True,
        layers={
            'foo': ops.pebble.Layer({
                'summary': 'bla',
                'description': 'deadbeef',
                'services': {'fooserv': {'startup': 'enabled'}},
            })
        },
        service_statuses={
            'fooserv': ops.pebble.ServiceStatus.ACTIVE,
            # todo: should we disallow setting status for services that aren't known YET?
            'barserv': starting_service_status,
        },
    )

    out = trigger(
        State(containers={container}),
        charm_type=PlanCharm,
        meta={'name': 'foo', 'containers': {'foo': {}}},
        event='pebble_ready',
    )

    def serv(name: str, obj: ServiceDict) -> ops.pebble.Service:
        return ops.pebble.Service(name, raw=obj)

    container = out.get_container(container.name)
    assert container.plan.services == {
        'barserv': serv('barserv', {'override': 'replace', 'startup': 'disabled'}),
        'fooserv': serv('fooserv', {'startup': 'enabled'}),
    }
    assert container.services['fooserv'].current == ops.pebble.ServiceStatus.ACTIVE
    assert container.services['fooserv'].startup == ops.pebble.ServiceStartup.ENABLED

    assert container.services['barserv'].current == ops.pebble.ServiceStatus.ACTIVE
    assert container.services['barserv'].startup == ops.pebble.ServiceStartup.DISABLED


def test_restart_unknown_service():
    # Pebble rejects the whole request when one of the names isn't in the plan, so a
    # running service is left running.
    layer = ops.pebble.Layer({'services': {'foo': {'override': 'replace', 'command': 'sleep'}}})
    container = Container(
        'foo',
        can_connect=True,
        layers={'layer1': layer},
        service_statuses={'foo': ops.pebble.ServiceStatus.ACTIVE},
    )
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.config_changed(), State(containers={container})) as mgr:
        with pytest.raises(ops.pebble.APIError) as excinfo:
            mgr.charm.unit.get_container('foo').restart('foo', 'typo')
        assert excinfo.value.code == 400
        state_out = mgr.run()
    services = state_out.get_container('foo').services
    assert services['foo'].current == ops.pebble.ServiceStatus.ACTIVE


class AddLayerWithoutOverrideCharm(ops.CharmBase):
    def __init__(self, framework: ops.Framework):
        super().__init__(framework)
        framework.observe(self.on['foo'].pebble_ready, self._on_pebble_ready)

    def _on_pebble_ready(self, event: ops.PebbleReadyEvent):
        event.workload.add_layer('charm', {'services': {'srv': {'command': 'sleep 1000'}}})


def test_add_layer_without_override(monkeypatch: pytest.MonkeyPatch):
    # Pebble rejects a layer without an override, even with nothing to combine it with. A layer
    # that is already in the State isn't checked, so the one here is accepted.
    monkeypatch.setenv('SCENARIO_BARE_CHARM_ERRORS', 'false')
    ctx = Context(AddLayerWithoutOverrideCharm, meta={'name': 'foo', 'containers': {'foo': {}}})
    state_layer = ops.pebble.Layer({'services': {'base': {'command': 'sleep 1000'}}})
    container = Container('foo', can_connect=True, layers={'base': state_layer})
    with pytest.raises(UncaughtCharmError) as excinfo:
        ctx.run(ctx.on.pebble_ready(container), State(containers={container}))
    assert isinstance(excinfo.value.__cause__, RuntimeError)
    assert str(excinfo.value.__cause__) == (
        '400 Bad Request: layer "charm" must define "override" for service "srv"'
    )


def test_exec_wait_error():
    state = State(
        containers={
            Container(
                name='foo',
                can_connect=True,
                execs={Exec(['foo'], stdout='hello pebble', return_code=1)},
            )
        }
    )

    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), state) as mgr:
        container = mgr.charm.unit.get_container('foo')
        proc = container.exec(['foo'])
        with pytest.raises(ops.pebble.ExecError) as exc_info:  # type: ignore
            proc.wait_output()
        assert exc_info.value.stdout == 'hello pebble'  # type: ignore


@pytest.mark.parametrize('command', (['foo'], ['foo', 'bar'], ['foo', 'bar', 'baz']))
def test_exec_wait_output(command: list[str]):
    state = State(
        containers={
            Container(
                name='foo',
                can_connect=True,
                execs={Exec(['foo'], stdout='hello pebble', stderr='oepsie')},
            )
        }
    )

    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), state) as mgr:
        container = mgr.charm.unit.get_container('foo')
        proc = container.exec(command)
        out, err = proc.wait_output()
        assert out == 'hello pebble'
        assert err == 'oepsie'
        assert ctx.exec_history[container.name][0].command == command


def test_exec_wait_output_error():
    state = State(
        containers={
            Container(
                name='foo',
                can_connect=True,
                execs={Exec(['foo'], stdout='hello pebble', return_code=1)},
            )
        }
    )

    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), state) as mgr:
        container = mgr.charm.unit.get_container('foo')
        proc = container.exec(['foo'])
        with pytest.raises(ops.pebble.ExecError):
            proc.wait_output()


# Real Pebble doesn't allow wait_output() when stdout was passed to exec(), so the
# wait_output() case only passes the failing stderr writer.
@pytest.mark.parametrize(
    ('stream', 'method'),
    [('stdout', 'wait'), ('stderr', 'wait'), ('stderr', 'wait_output')],
)
@pytest.mark.parametrize('return_code', [0, 7])
def test_exec_writer_error(stream: str, method: str, return_code: int):
    error = OSError('disk full')

    class FailingWriter(io.StringIO):
        def write(self, value: str) -> int:
            raise error

    healthy = io.StringIO()
    writers: dict[str, io.StringIO | None] = {'stdout': healthy, 'stderr': healthy}
    writers[stream] = FailingWriter()
    if method == 'wait_output':
        writers['stdout'] = None
    expected_healthy = 'err' if stream == 'stdout' else ('out' if method == 'wait' else '')
    state = State(
        containers=[
            Container(
                name='foo',
                can_connect=True,
                execs={Exec(['foo'], stdout='out', stderr='err', return_code=return_code)},
            )
        ]
    )
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), state) as mgr:
        container = mgr.charm.unit.get_container('foo')
        proc = container.exec(['foo'], stdout=writers['stdout'], stderr=writers['stderr'])
        assert healthy.getvalue() == expected_healthy
        assert len(ctx.exec_history['foo']) == 1
        assert ctx.exec_history['foo'][0].command == ['foo']
        assert proc.stdin is not None
        proc.stdin.write('input')
        with pytest.raises(OSError) as exc_info:
            getattr(proc, method)()
        assert exc_info.value is error
        assert ctx.exec_history['foo'][0].stdin == 'input'
        assert len(ctx.exec_history['foo']) == 1
        assert healthy.getvalue() == expected_healthy


def _bytes_exec_state(return_code: int = 0) -> State:
    return State(
        containers={
            Container(
                name='foo',
                can_connect=True,
                execs={Exec(['foo'], stdout='café', stderr='err', return_code=return_code)},
            )
        }
    )


def test_exec_bytes_writers():
    # With encoding=None, Pebble writes bytes to the stdout and stderr writers.
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), _bytes_exec_state()) as mgr:
        container = mgr.charm.unit.get_container('foo')
        stdout = io.BytesIO()
        stderr = io.BytesIO()
        proc = container.exec(['foo'], stdout=stdout, stderr=stderr, encoding=None)
        proc.wait()
        assert stdout.getvalue() == 'café'.encode()
        assert stderr.getvalue() == b'err'


def test_exec_bytes_wait_output():
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), _bytes_exec_state()) as mgr:
        container = mgr.charm.unit.get_container('foo')
        proc = container.exec(['foo'], encoding=None)
        assert proc.stdin is not None
        proc.stdin.write(b'input')
        assert proc.wait_output() == ('café'.encode(), b'err')
        assert ctx.exec_history['foo'][0].stdin == b'input'


def test_exec_bytes_wait_output_error():
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), _bytes_exec_state(return_code=1)) as mgr:
        container = mgr.charm.unit.get_container('foo')
        proc = container.exec(['foo'], encoding=None)
        with pytest.raises(ops.pebble.ExecError) as exc_info:  # type: ignore
            proc.wait_output()
        assert exc_info.value.stdout == 'café'.encode()  # type: ignore
        assert exc_info.value.stderr == b'err'  # type: ignore


def test_exec_text_writer_without_encoding():
    # With encoding=None, Pebble writes bytes, so a text writer fails, and the
    # error is raised from wait().
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), _bytes_exec_state()) as mgr:
        container = mgr.charm.unit.get_container('foo')
        proc = container.exec(['foo'], stdout=io.StringIO(), encoding=None)  # type: ignore
        with pytest.raises(TypeError):
            proc.wait()  # type: ignore


@pytest.mark.parametrize(
    ('stdin', 'encoding', 'message'),
    [
        ('input', None, 'encoding must be set if stdin is str'),
        (b'input', 'utf-8', 'encoding must be None if stdin is bytes'),
    ],
)
def test_exec_stdin_encoding_mismatch(stdin: str | bytes, encoding: str | None, message: str):
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), _bytes_exec_state()) as mgr:
        container = mgr.charm.unit.get_container('foo')
        with pytest.raises(ValueError, match=message):
            container.exec(['foo'], stdin=stdin, encoding=encoding)  # type: ignore
        assert ctx.exec_history.get('foo', []) == []


def test_exec_writer_errors_preserve_first():
    # Real Pebble writes each stream in its own thread, so which error it raises when
    # both writers fail depends on timing. Failing stdout first is only what the mock does.
    calls: list[str] = []
    first = RuntimeError('stdout failed')
    second = OSError('stderr failed')

    class FailingWriter(io.StringIO):
        def __init__(self, name: str, error: Exception):
            super().__init__()
            self.name = name
            self.error = error

        def write(self, value: str) -> int:
            calls.append(self.name)
            raise self.error

    state = State(
        containers=[
            Container(
                name='foo',
                can_connect=True,
                execs={Exec(['foo'], stdout='out', stderr='err', return_code=7)},
            )
        ]
    )
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), state) as mgr:
        proc = mgr.charm.unit.get_container('foo').exec(
            ['foo'], stdout=FailingWriter('stdout', first), stderr=FailingWriter('stderr', second)
        )
        assert calls == ['stdout', 'stderr']
        assert len(ctx.exec_history['foo']) == 1
        with pytest.raises(RuntimeError) as exc_info:
            proc.wait()
        assert exc_info.value is first
        assert calls == ['stdout', 'stderr']


@pytest.mark.parametrize('stdin_kind', ['encode', 'read'])
@pytest.mark.parametrize('method', ['wait', 'wait_output'])
def test_exec_stdin_error(stdin_kind: str, method: str):
    class ReadRaises(io.StringIO):
        def read(self, size: int | None = -1) -> str:
            raise ValueError('I/O operation on closed file.')

    stdin, expected, recorded = {
        'encode': (io.StringIO('héllo'), UnicodeEncodeError, 'héllo'),
        'read': (ReadRaises(), ValueError, None),
    }[stdin_kind]
    state = State(
        containers=[Container(name='foo', can_connect=True, execs={Exec(['foo'], stdout='out')})]
    )
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), state) as mgr:
        container = mgr.charm.unit.get_container('foo')
        proc = container.exec(['foo'], stdin=stdin, encoding='ascii')
        assert ctx.exec_history['foo'][0].stdin == recorded
        with pytest.raises(expected):
            getattr(proc, method)()


def test_exec_stdin_str_encode_error():
    state = State(containers=[Container(name='foo', can_connect=True, execs={Exec(['foo'])})])
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), state) as mgr:
        container = mgr.charm.unit.get_container('foo')
        # The real client encodes str input in exec(), not in a thread.
        with pytest.raises(UnicodeEncodeError):
            container.exec(['foo'], stdin='héllo', encoding='ascii')


def test_pebble_custom_notice():
    notices = [
        Notice(key='example.com/foo'),
        Notice(key='example.com/bar', last_data={'a': 'b'}),
        Notice(key='example.com/baz', occurrences=42),
    ]
    container = Container(
        name='foo',
        can_connect=True,
        notices=notices,
    )

    state = State(containers=[container])
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.pebble_custom_notice(container=container, notice=notices[-1]), state) as mgr:
        container = mgr.charm.unit.get_container('foo')
        assert container.get_notices() == [n._to_ops() for n in notices]


class NotifyingCharm(ops.CharmBase):
    def __init__(self, framework: ops.Framework):
        super().__init__(framework)
        framework.observe(self.on.start, self._on_start)

    def _on_start(self, _: ops.StartEvent):
        container = self.unit.get_container('foo')
        self.notice_id = container.pebble.notify(
            ops.pebble.NoticeType.CUSTOM, 'example.com/new', data={'k': 'v'}
        )


def test_pebble_notify_ids_and_state():
    existing = Notice(key='example.com/old', id='1')
    container = Container(name='foo', can_connect=True, notices=[existing])
    ctx = Context(NotifyingCharm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), State(containers={container})) as mgr:
        state_out = mgr.run()
        # The new notice continues from the IDs already in the state.
        assert mgr.charm.notice_id == '2'
    notices = state_out.get_container('foo').notices
    assert [notice.id for notice in notices] == ['1', '2']
    assert notices[1].key == 'example.com/new'
    assert notices[1].last_data == {'k': 'v'}
    assert notices[1].occurrences == 1


def test_mount_relative_source(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch):
    (tmp_path / 'src').mkdir()
    (tmp_path / 'src' / 'file.txt').write_text('hello')
    monkeypatch.chdir(tmp_path)
    container = Container(
        name='foo', can_connect=True, mounts={'foo': Mount(location='/foo', source='src')}
    )
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), State(containers={container})) as mgr:
        with mgr.charm.unit.get_container('foo').pull('/foo/file.txt') as f:
            assert f.read() == 'hello'


class CustomNoticeCharm(ops.CharmBase):
    key: str
    data: dict[str, str]
    user_id: int
    first_occurred: datetime.datetime
    last_occurred: datetime.datetime
    last_repeated: datetime.datetime
    occurrences: int
    repeat_after: datetime.timedelta
    expire_after: datetime.timedelta

    def __init__(self, framework: ops.Framework):
        super().__init__(framework)
        framework.observe(self.on.foo_pebble_custom_notice, self._on_custom_notice)

    def _on_custom_notice(self, event: ops.PebbleCustomNoticeEvent):
        notice = event.notice
        assert notice.type == ops.pebble.NoticeType.CUSTOM
        assert notice.key == self.key
        assert notice.last_data == self.data
        assert notice.user_id == self.user_id
        assert notice.first_occurred == self.first_occurred
        assert notice.last_occurred == self.last_occurred
        assert notice.last_repeated == self.last_repeated
        assert notice.occurrences == self.occurrences
        assert notice.repeat_after == self.repeat_after
        assert notice.expire_after == self.expire_after


def test_pebble_custom_notice_in_charm(monkeypatch: pytest.MonkeyPatch):
    key = 'example.com/test/charm'
    data = {'foo': 'bar'}
    user_id = 100
    first_occurred = datetime.datetime(1979, 1, 25, 11, 0, 0)
    last_occurred = datetime.datetime(2006, 8, 28, 13, 28, 0)
    last_repeated = datetime.datetime(2023, 9, 4, 9, 0, 0)
    occurrences = 42
    repeat_after = datetime.timedelta(days=7)
    expire_after = datetime.timedelta(days=365)

    monkeypatch.setattr(CustomNoticeCharm, 'key', key, raising=False)
    monkeypatch.setattr(CustomNoticeCharm, 'data', data, raising=False)
    monkeypatch.setattr(CustomNoticeCharm, 'user_id', user_id, raising=False)
    monkeypatch.setattr(CustomNoticeCharm, 'first_occurred', first_occurred, raising=False)
    monkeypatch.setattr(CustomNoticeCharm, 'last_occurred', last_occurred, raising=False)
    monkeypatch.setattr(CustomNoticeCharm, 'last_repeated', last_repeated, raising=False)
    monkeypatch.setattr(CustomNoticeCharm, 'occurrences', occurrences, raising=False)
    monkeypatch.setattr(CustomNoticeCharm, 'repeat_after', repeat_after, raising=False)
    monkeypatch.setattr(CustomNoticeCharm, 'expire_after', expire_after, raising=False)

    notices = [
        Notice('example.com/test/other'),
        Notice('example.org/test/charm', last_data={'foo': 'baz'}),
        Notice(
            key,
            last_data=data,
            user_id=user_id,
            first_occurred=first_occurred,
            last_occurred=last_occurred,
            last_repeated=last_repeated,
            occurrences=occurrences,
            repeat_after=repeat_after,
            expire_after=expire_after,
        ),
    ]
    container = Container(
        name='foo',
        can_connect=True,
        notices=notices,
    )
    state = State(containers=[container])
    ctx = Context(CustomNoticeCharm, meta={'name': 'foo', 'containers': {'foo': {}}})
    ctx.run(ctx.on.pebble_custom_notice(container=container, notice=notices[-1]), state)


def test_get_notices_by_type():
    custom = Notice('example.com/foo')
    change_update = Notice('123', type=pebble.NoticeType.CHANGE_UPDATE)
    container = Container(name='foo', can_connect=True, notices=[custom, change_update])
    state = State(containers={container})
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), state) as mgr:
        ops_container = mgr.charm.unit.get_container('foo')
        assert ops_container.get_notices(types=[pebble.NoticeType.CUSTOM]) == [custom._to_ops()]
        assert ops_container.get_notices(types=['change-update']) == [change_update._to_ops()]


class CheckFailedCharm(ops.CharmBase):
    infos: list[ops.LazyCheckInfo]

    def __init__(self, framework: ops.Framework):
        super().__init__(framework)
        framework.observe(self.on.foo_pebble_check_failed, self._on_check_failed)

    def _on_check_failed(self, event: ops.PebbleCheckFailedEvent):
        self.infos.append(event.info)


@pytest.fixture
def capture_info_failure_charm(monkeypatch: pytest.MonkeyPatch) -> type[CheckFailedCharm]:
    monkeypatch.setattr(CheckFailedCharm, 'infos', [], raising=False)
    return CheckFailedCharm


def test_pebble_check_failed(capture_info_failure_charm: type[CheckFailedCharm]):
    ctx = Context(capture_info_failure_charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    layer = ops.pebble.Layer({
        'checks': {'http-check': {'override': 'replace', 'startup': 'enabled', 'threshold': 3}}
    })
    assert layer.checks['http-check'].threshold is not None
    check = CheckInfo(
        'http-check',
        successes=3,
        failures=7,
        status=ops.pebble.CheckStatus.DOWN,
        level=ops.pebble.CheckLevel(layer.checks['http-check'].level),
        startup=ops.pebble.CheckStartup(layer.checks['http-check'].startup),
        threshold=layer.checks['http-check'].threshold,
    )
    container = Container('foo', check_infos={check}, layers={'layer1': layer})
    state = State(containers={container})
    ctx.run(ctx.on.pebble_check_failed(container, check), state=state)
    infos = capture_info_failure_charm.infos
    assert len(infos) == 1
    assert infos[0].name == 'http-check'
    assert infos[0].status == ops.pebble.CheckStatus.DOWN
    assert infos[0].successes == 3
    assert infos[0].failures == 7


class CheckRecoveredCharm(ops.CharmBase):
    infos: list[ops.LazyCheckInfo]

    def __init__(self, framework: ops.Framework):
        super().__init__(framework)
        framework.observe(self.on.foo_pebble_check_recovered, self._on_check_recovered)

    def _on_check_recovered(self, event: ops.PebbleCheckRecoveredEvent):
        self.infos.append(event.info)


@pytest.fixture
def capture_info_recovered_charm(monkeypatch: pytest.MonkeyPatch) -> type[CheckRecoveredCharm]:
    monkeypatch.setattr(CheckRecoveredCharm, 'infos', [], raising=False)
    return CheckRecoveredCharm


def test_pebble_check_recovered(capture_info_recovered_charm: type[CheckRecoveredCharm]):
    ctx = Context(capture_info_recovered_charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    layer = ops.pebble.Layer({
        'checks': {'http-check': {'override': 'replace', 'startup': 'enabled', 'threshold': 3}}
    })
    assert layer.checks['http-check'].threshold is not None
    check = CheckInfo(
        'http-check',
        successes=None,
        status=ops.pebble.CheckStatus.UP,
        level=ops.pebble.CheckLevel(layer.checks['http-check'].level),
        startup=ops.pebble.CheckStartup(layer.checks['http-check'].startup),
        threshold=layer.checks['http-check'].threshold,
    )
    container = Container('foo', check_infos={check}, layers={'layer1': layer})
    state = State(containers={container})
    ctx.run(ctx.on.pebble_check_recovered(container, check), state=state)
    infos = capture_info_recovered_charm.infos
    assert len(infos) == 1
    assert infos[0].name == 'http-check'
    assert infos[0].status == ops.pebble.CheckStatus.UP
    assert infos[0].successes is None
    assert infos[0].failures == 0


class DoubleCharm(ops.CharmBase):
    foo_infos: list[ops.LazyCheckInfo]
    bar_infos: list[ops.LazyCheckInfo]

    def __init__(self, framework: ops.Framework):
        super().__init__(framework)
        framework.observe(self.on.foo_pebble_check_failed, self._on_foo_check_failed)
        framework.observe(self.on.bar_pebble_check_failed, self._on_bar_check_failed)

    def _on_foo_check_failed(self, event: ops.PebbleCheckFailedEvent):
        self.foo_infos.append(event.info)

    def _on_bar_check_failed(self, event: ops.PebbleCheckFailedEvent):
        self.bar_infos.append(event.info)


@pytest.fixture
def capture_info_double_charm(monkeypatch: pytest.MonkeyPatch) -> type[DoubleCharm]:
    monkeypatch.setattr(DoubleCharm, 'foo_infos', [], raising=False)
    monkeypatch.setattr(DoubleCharm, 'bar_infos', [], raising=False)
    return DoubleCharm


def test_pebble_check_failed_two_containers(capture_info_double_charm: type[DoubleCharm]):
    ctx = Context(
        capture_info_double_charm, meta={'name': 'foo', 'containers': {'foo': {}, 'bar': {}}}
    )

    layer = ops.pebble.Layer({
        'checks': {'http-check': {'override': 'replace', 'startup': 'enabled', 'threshold': 3}}
    })
    assert layer.checks['http-check'].threshold is not None
    check = CheckInfo(
        'http-check',
        failures=7,
        status=ops.pebble.CheckStatus.DOWN,
        level=ops.pebble.CheckLevel(layer.checks['http-check'].level),
        startup=ops.pebble.CheckStartup(layer.checks['http-check'].startup),
        threshold=layer.checks['http-check'].threshold,
    )
    foo_container = Container('foo', check_infos={check}, layers={'layer1': layer})
    bar_container = Container('bar', check_infos={check}, layers={'layer1': layer})
    state = State(containers={foo_container, bar_container})
    ctx.run(ctx.on.pebble_check_failed(foo_container, check), state=state)
    foo_infos = DoubleCharm.foo_infos
    bar_infos = DoubleCharm.bar_infos
    assert len(foo_infos) == 1
    assert foo_infos[0].name == 'http-check'
    assert foo_infos[0].status == ops.pebble.CheckStatus.DOWN
    assert foo_infos[0].successes == 0
    assert foo_infos[0].failures == 7
    assert len(bar_infos) == 0


class LayerCharm(ops.CharmBase):
    def __init__(self, framework: ops.Framework):
        super().__init__(framework)
        framework.observe(self.on.foo_pebble_ready, self._on_foo_ready)

    def _on_foo_ready(self, _: ops.EventBase):
        self.unit.get_container('foo').add_layer(
            'foo',
            {'checks': {'chk1': {'override': 'replace'}}},
        )


def test_pebble_add_layer():
    ctx = Context(LayerCharm, meta={'name': 'foo', 'containers': {'foo': {}}})
    container = Container('foo', can_connect=True)
    state_out = ctx.run(ctx.on.pebble_ready(container), state=State(containers={container}))
    chk1_info = state_out.get_container('foo').get_check_info('chk1')
    assert chk1_info.status == ops.pebble.CheckStatus.UP


class StartCharm(ops.CharmBase):
    def __init__(self, framework: ops.Framework):
        super().__init__(framework)
        framework.observe(self.on.foo_pebble_ready, self._on_foo_ready)
        framework.observe(self.on.config_changed, self._on_config_changed)

    def _on_foo_ready(self, _: ops.EventBase):
        container = self.unit.get_container('foo')
        container.add_layer(
            'foo',
            {
                'checks': {
                    'chk1': {
                        'override': 'replace',
                        'startup': 'disabled',
                        'threshold': 3,
                    }
                }
            },
        )

    def _on_config_changed(self, _: ops.EventBase):
        container = self.unit.get_container('foo')
        container.start_checks('chk1')


def test_pebble_start_check():
    ctx = Context(StartCharm, meta={'name': 'foo', 'containers': {'foo': {}}})
    container = Container('foo', can_connect=True)

    # Ensure that it starts as inactive.
    state_out = ctx.run(ctx.on.pebble_ready(container), state=State(containers={container}))
    chk1_info = state_out.get_container('foo').get_check_info('chk1')
    assert chk1_info.status == ops.pebble.CheckStatus.INACTIVE

    # Verify that start_checks works.
    state_out = ctx.run(ctx.on.config_changed(), state=state_out)
    chk1_info = state_out.get_container('foo').get_check_info('chk1')
    assert chk1_info.status == ops.pebble.CheckStatus.UP


@pytest.fixture
def reset_security_logging():
    """Ensure that we get a fresh juju-log for the security logging."""
    _get_juju_log_and_app_id.cache_clear()
    yield


class StopCharm(ops.CharmBase):
    def __init__(self, framework: ops.Framework):
        super().__init__(framework)
        framework.observe(self.on.config_changed, self._on_config_changed)

    def _on_config_changed(self, _: ops.EventBase):
        container = self.unit.get_container('foo')
        container.stop_checks('chk1')


def test_pebble_stop_check(reset_security_logging: None):
    ctx = Context(StopCharm, meta={'name': 'foo', 'containers': {'foo': {}}})

    layer = ops.pebble.Layer({
        'checks': {'chk1': {'override': 'replace', 'startup': 'enabled', 'threshold': 3}}
    })
    assert layer.checks['chk1'].threshold is not None
    info_in = CheckInfo(
        'chk1',
        status=ops.pebble.CheckStatus.UP,
        level=ops.pebble.CheckLevel(layer.checks['chk1'].level),
        startup=ops.pebble.CheckStartup(layer.checks['chk1'].startup),
        threshold=layer.checks['chk1'].threshold,
    )
    container = Container(
        'foo',
        can_connect=True,
        check_infos=frozenset({info_in}),
        layers={'layer1': layer},
    )
    state_out = ctx.run(ctx.on.config_changed(), state=State(containers={container}))
    info_out = state_out.get_container('foo').get_check_info('chk1')
    assert info_out.status == ops.pebble.CheckStatus.INACTIVE


def test_pebble_check_validation_and_ordering():
    class ValidationCharm(ops.CharmBase):
        def __init__(self, framework: ops.Framework):
            super().__init__(framework)
            framework.observe(self.on.config_changed, self._on_config_changed)

        def _on_config_changed(self, _: ops.EventBase):
            container = self.unit.get_container('foo')
            with pytest.raises(ops.pebble.APIError) as exc_info:
                container.start_checks('a-off', 'unknown-b', 'unknown-a')
            assert exc_info.value.code == 400
            assert (
                exc_info.value.message
                == 'cannot start checks: cannot find checks in plan: unknown-a, unknown-b'
            )
            with pytest.raises(ops.pebble.APIError) as exc_info:
                container.stop_checks('z-up', 'unknown-a')
            assert exc_info.value.code == 400
            assert (
                exc_info.value.message
                == 'cannot stop checks: cannot find checks in plan: unknown-a'
            )

    layer = ops.pebble.Layer({
        'checks': {
            'z-up': {'override': 'replace', 'startup': 'enabled', 'threshold': 3},
            'a-off': {'override': 'replace', 'startup': 'disabled', 'threshold': 3},
        }
    })
    check_infos = frozenset({
        CheckInfo(
            'z-up',
            status=ops.pebble.CheckStatus.UP,
            level=ops.pebble.CheckLevel.UNSET,
            startup=ops.pebble.CheckStartup.ENABLED,
            threshold=3,
        ),
        CheckInfo(
            'a-off',
            status=ops.pebble.CheckStatus.INACTIVE,
            level=ops.pebble.CheckLevel.UNSET,
            startup=ops.pebble.CheckStartup.DISABLED,
            threshold=3,
        ),
    })
    ctx = Context(ValidationCharm, meta={'name': 'foo', 'containers': {'foo': {}}})
    container = Container(
        'foo', can_connect=True, check_infos=check_infos, layers={'layer': layer}
    )
    state_out = ctx.run(ctx.on.config_changed(), state=State(containers={container}))
    assert (
        state_out.get_container('foo').get_check_info('a-off').status
        == ops.pebble.CheckStatus.INACTIVE
    )
    assert (
        state_out.get_container('foo').get_check_info('z-up').status == ops.pebble.CheckStatus.UP
    )

    with ctx(ctx.on.start(), state=State(containers={container})) as mgr:
        mgr.run()
        pebble_client = mgr.charm.unit.get_container('foo').pebble
        assert [info.name for info in pebble_client.get_checks()] == ['a-off', 'z-up']
        with pytest.raises(ops.pebble.APIError) as exc_info:
            pebble_client.start_checks([])
        assert exc_info.value.code == 400
        assert exc_info.value.message == 'must specify checks for start action'
        with pytest.raises(ops.pebble.APIError) as exc_info:
            pebble_client.stop_checks([])
        assert exc_info.value.code == 400
        assert exc_info.value.message == 'must specify checks for stop action'
        assert pebble_client.start_checks(['z-up', 'a-off']) == ['a-off']
        assert pebble_client.stop_checks(['z-up', 'a-off']) == ['a-off', 'z-up']


@pytest.mark.parametrize('action', ['start', 'stop'])
def test_pebble_check_in_plan_without_check_info(action: str):
    layer = ops.pebble.Layer({
        'checks': {
            'known': {'override': 'replace', 'startup': 'enabled', 'threshold': 3},
            'no-info': {'override': 'replace', 'startup': 'enabled', 'threshold': 3},
        }
    })
    known = CheckInfo(
        'known',
        status=(
            ops.pebble.CheckStatus.INACTIVE if action == 'start' else ops.pebble.CheckStatus.UP
        ),
        startup=ops.pebble.CheckStartup.ENABLED,
        threshold=3,
    )
    ctx = Context(ops.CharmBase, meta={'name': 'foo', 'containers': {'foo': {}}})
    container = Container('foo', can_connect=True, check_infos={known}, layers={'layer': layer})
    with ctx(ctx.on.start(), state=State(containers={container})) as mgr:
        mgr.run()
        pebble_client = mgr.charm.unit.get_container('foo').pebble
        change_checks = getattr(pebble_client, f'{action}_checks')
        # Only the check that isn't in the plan is reported, and nothing is changed.
        with pytest.raises(ops.pebble.APIError) as exc_info:
            change_checks(['known', 'no-info', 'unknown'])
        assert exc_info.value.code == 400
        assert (
            exc_info.value.message
            == f'cannot {action} checks: cannot find checks in plan: unknown'
        )
        # A check in the plan without a check info is skipped.
        assert change_checks(['no-info']) == []
        assert change_checks(['no-info', 'known']) == ['known']


class ReplanCharm(ops.CharmBase):
    def __init__(self, framework: ops.Framework):
        super().__init__(framework)
        framework.observe(self.on.config_changed, self._on_config_changed)

    def _on_config_changed(self, _: ops.EventBase):
        container = self.unit.get_container('foo')
        container.replan()


def test_pebble_replan_checks():
    ctx = Context(ReplanCharm, meta={'name': 'foo', 'containers': {'foo': {}}})
    layer = ops.pebble.Layer({
        'checks': {'chk1': {'override': 'replace', 'startup': 'enabled', 'threshold': 3}}
    })
    assert layer.checks['chk1'].threshold is not None
    info_in = CheckInfo(
        'chk1',
        status=ops.pebble.CheckStatus.INACTIVE,
        level=ops.pebble.CheckLevel(layer.checks['chk1'].level),
        startup=ops.pebble.CheckStartup(layer.checks['chk1'].startup),
        threshold=layer.checks['chk1'].threshold,
    )
    container = Container(
        'foo',
        can_connect=True,
        check_infos=frozenset({info_in}),
        layers={'layer1': layer},
    )
    state_out = ctx.run(ctx.on.config_changed(), state=State(containers={container}))
    info_out = state_out.get_container('foo').get_check_info('chk1')
    assert info_out.status == ops.pebble.CheckStatus.UP


class PlanReaderCharm(ops.CharmBase):
    plan: dict[str, object] | None = None

    def __init__(self, framework: ops.Framework):
        super().__init__(framework)
        framework.observe(self.on['foo'].pebble_ready, self._on_pebble_ready)

    def _on_pebble_ready(self, event: ops.PebbleReadyEvent):
        PlanReaderCharm.plan = dict(event.workload.get_plan().to_dict())


def test_unknown_layer_fields_reach_the_plan():
    # Pebble fields that aren't modelled, here made-up ones, are kept in the
    # plan the charm sees, with the entries of each layer merged. A later layer's
    # entry replaces an earlier one with the same name.
    layer = ops.pebble.Layer(
        """
services:
  svc:
    override: replace
    command: echo
    foo: wl
foos:
  wl: {override: replace, user: alice}
  wl2: {override: replace, user: bob}
"""
    )
    other = ops.pebble.Layer(
        """
foos:
  wl: {override: replace, user: carol}
"""
    )
    container = Container('foo', can_connect=True, layers={'base': layer, 'other': other})
    ctx = Context(PlanReaderCharm, meta={'name': 'foo', 'containers': {'foo': {}}})
    ctx.run(ctx.on.pebble_ready(container), State(containers={container}))
    assert PlanReaderCharm.plan == {
        'services': {'svc': {'override': 'replace', 'command': 'echo', 'foo': 'wl'}},
        'foos': {
            'wl': {'override': 'replace', 'user': 'carol'},
            'wl2': {'override': 'replace', 'user': 'bob'},
        },
    }
    assert container.plan.to_dict() == PlanReaderCharm.plan


class ZeroThresholdCharm(ops.CharmBase):
    def __init__(self, framework: ops.Framework):
        super().__init__(framework)
        framework.observe(self.on['foo'].pebble_ready, self._on_pebble_ready)

    def _on_pebble_ready(self, event: ops.PebbleReadyEvent):
        layer = ops.pebble.Layer({
            'checks': {
                'chk1': {'override': 'replace', 'threshold': 0, 'exec': {'command': 'true'}}
            }
        })
        event.workload.add_layer('base', layer, combine=True)
        event.workload.replan()


def test_check_threshold_of_zero_defaults_to_three():
    # Pebble treats a check threshold of 0 as unset, and reports the default of 3.
    ctx = Context(ZeroThresholdCharm, meta={'name': 'foo', 'containers': {'foo': {}}})
    container = Container('foo', can_connect=True)
    state_out = ctx.run(ctx.on.pebble_ready(container), State(containers={container}))
    assert state_out.get_container('foo').get_check_info('chk1').threshold == 3
    # The output state, with the threshold Pebble reports, is consistent.
    ctx.run(ctx.on.update_status(), state_out)


class ReplanOnlyCharm(ops.CharmBase):
    def __init__(self, framework: ops.Framework):
        super().__init__(framework)
        framework.observe(self.on['foo'].pebble_ready, self._on_pebble_ready)

    def _on_pebble_ready(self, event: ops.PebbleReadyEvent):
        event.workload.replan()


def test_replan_reports_a_zero_threshold_from_an_existing_layer_as_three():
    # The layer is already in the state, with no CheckInfo, and the charm only replans.
    layer = ops.pebble.Layer({
        'checks': {'chk1': {'override': 'replace', 'threshold': 0, 'exec': {'command': 'true'}}}
    })
    ctx = Context(ReplanOnlyCharm, meta={'name': 'foo', 'containers': {'foo': {}}})
    container = Container('foo', can_connect=True, layers={'base': layer})
    state_out = ctx.run(ctx.on.pebble_ready(container), State(containers={container}))
    assert state_out.get_container('foo').get_check_info('chk1').threshold == 3


class CombineLayerCharm(ops.CharmBase):
    layer_name: str
    layer_dict: LayerDict
    combine: bool

    def __init__(self, framework: ops.Framework):
        super().__init__(framework)
        framework.observe(self.on['my-container'].pebble_ready, self._on_pebble_ready)

    def _on_pebble_ready(self, _: ops.PebbleReadyEvent):
        container = self.unit.get_container('my-container')
        container.add_layer(
            self.layer_name, ops.pebble.Layer(self.layer_dict), combine=self.combine
        )


@pytest.mark.parametrize(
    'combine,new_layer_name',
    [
        (False, 'new-layer'),
        (True, 'base'),
    ],
)
@pytest.mark.parametrize(
    'new_layer_dict',
    [
        {
            'checks': {
                'server-ready': {
                    'override': 'merge',
                    'level': 'ready',
                    'http': {'url': 'http://localhost:5050/version'},
                }
            }
        },
        {
            'checks': {
                'server-ready': {
                    'override': 'merge',
                    'level': 'alive',
                    'threshold': 30,
                    'startup': 'disabled',
                    'http': {'url': 'http://localhost:5050/version'},
                }
            }
        },
    ],
)
def test_add_layer_merge_check(
    monkeypatch: pytest.MonkeyPatch, new_layer_name: str, combine: bool, new_layer_dict: LayerDict
):
    monkeypatch.setattr(CombineLayerCharm, 'layer_name', new_layer_name, raising=False)
    monkeypatch.setattr(CombineLayerCharm, 'layer_dict', new_layer_dict, raising=False)
    monkeypatch.setattr(CombineLayerCharm, 'combine', combine, raising=False)

    ctx = Context(CombineLayerCharm, meta={'name': 'foo', 'containers': {'my-container': {}}})
    layer_in = ops.pebble.Layer({
        'checks': {
            'server-ready': {
                'override': 'replace',
                'level': 'ready',
                'startup': 'enabled',
                'threshold': 10,
                'http': {'url': 'http://localhost:5000/version'},
            }
        }
    })
    assert layer_in.checks['server-ready'].threshold is not None
    check_in = CheckInfo(
        'server-ready',
        level=ops.pebble.CheckLevel(layer_in.checks['server-ready'].level),
        threshold=layer_in.checks['server-ready'].threshold,
        startup=ops.pebble.CheckStartup(layer_in.checks['server-ready'].startup),
    )
    container_in = Container(
        'my-container',
        can_connect=True,
        layers={'base': layer_in},
        check_infos={check_in},
    )
    assert container_in.get_check_info('server-ready').level == ops.pebble.CheckLevel.READY
    state_in = State(containers={container_in})

    state_out = ctx.run(ctx.on.pebble_ready(container_in), state_in)

    check_out = state_out.get_container(container_in.name).get_check_info('server-ready')
    new_layer_check = new_layer_dict.get('checks', {}).get('server-ready', {})
    assert check_out.level == ops.pebble.CheckLevel(new_layer_check.get('level', 'ready'))
    assert check_out.startup == ops.pebble.CheckStartup(new_layer_check.get('startup', 'enabled'))
    assert check_out.threshold == new_layer_check.get('threshold', 10)


@pytest.mark.parametrize('layer1_name,layer2_name', [('a-base', 'b-base'), ('b-base', 'a-base')])
def test_layers_merge_in_plan(layer1_name: str, layer2_name: str):
    layer1_dict: LayerDict = {
        'services': {
            'server': {
                'override': 'replace',
                'command': '/bin/sleep 10',
                'summary': 'sum',
                'description': 'desc',
                'startup': 'enabled',
            },
        },
        'checks': {
            'server-ready': {
                'override': 'replace',
                'level': 'ready',
                'startup': 'enabled',
                'threshold': 10,
                'period': '1s',
                'timeout': '28s',
                'http': {'url': 'http://localhost:5000/version'},
            }
        },
        'log-targets': {
            'loki': {
                'override': 'replace',
                'type': 'loki',
                'location': 'https://loki.example.com',
                'services': ['server'],
                'labels': {'foo': 'bar'},
            }
        },
    }
    layer2_dict: LayerDict = {
        'services': {
            'server': {
                'override': 'merge',
                'command': '/bin/sleep 20',
            }
        },
        'checks': {
            'server-ready': {
                'override': 'merge',
                'level': 'alive',
                'http': {'url': 'http://localhost:5050/version'},
            }
        },
        'log-targets': {
            'loki': {
                'override': 'merge',
                'location': 'https://loki2.example.com',
            },
        },
    }
    layer1 = ops.pebble.Layer(layer1_dict)
    layer2 = ops.pebble.Layer(layer2_dict)

    ctx = Context(ops.CharmBase, meta={'name': 'foo', 'containers': {'my-container': {}}})
    # TODO also a starting layer.
    container = Container('my-container', can_connect=True)

    with ctx(ctx.on.update_status(), State(containers={container})) as mgr:
        mgr.charm.unit.get_container('my-container').add_layer(layer1_name, layer1)
        mgr.charm.unit.get_container('my-container').add_layer(layer2_name, layer2)
        state_out = mgr.run()

    plan = state_out.get_container(container.name).plan

    service = plan.services['server']
    assert service.summary == 'sum'
    assert service.description == 'desc'
    # Service.startup is always a string, even though we have the enum.
    assert service.startup == ops.pebble.ServiceStartup.ENABLED.value
    assert service.override == 'replace'
    assert service.command == '/bin/sleep 20'

    check = plan.checks['server-ready']
    assert check.startup == ops.pebble.CheckStartup.ENABLED
    assert check.threshold == 10
    assert check.period == '1s'
    assert check.timeout == '28s'
    assert check.override == 'replace'
    assert check.level == ops.pebble.CheckLevel.ALIVE
    http = check.http
    assert http is not None
    assert http.get('url') == 'http://localhost:5050/version'

    log_target = plan.log_targets['loki']
    assert log_target.type == 'loki'
    assert log_target.services == ['server']
    assert log_target.labels == {'foo': 'bar'}
    assert log_target.override == 'replace'
    assert log_target.location == 'https://loki2.example.com'


def test_plan_accessed_twice_does_not_accumulate_list_fields():
    """Regression test: accessing .plan multiple times must not mutate original layers.

    When rendering services/checks/log_targets, storing a direct reference to
    a layer's object means that a subsequent merge call mutates the original.
    This causes list fields (after, before, requires, services) to accumulate
    duplicates on each access.
    """
    layer1 = pebble.Layer({
        'services': {
            'svc-a': {
                'override': 'replace',
                'command': '/bin/a',
                'after': ['other'],
                'before': ['another'],
                'requires': ['dep'],
            },
        },
        'checks': {
            'chk-a': {
                'override': 'replace',
                'level': 'ready',
                'http': {'url': 'http://localhost:8080'},
            },
        },
        'log-targets': {
            'lt-a': {
                'override': 'replace',
                'type': 'loki',
                'location': 'https://loki.example.com',
                'services': ['svc-a'],
            },
        },
    })
    layer2 = pebble.Layer({
        'services': {
            'svc-a': {
                'override': 'merge',
                'command': '/bin/a2',
                'after': ['redis'],
                'before': ['cleanup'],
                'requires': ['dep2'],
            },
        },
        'checks': {
            'chk-a': {
                'override': 'merge',
                'level': 'alive',
            },
        },
        'log-targets': {
            'lt-a': {
                'override': 'merge',
                'location': 'https://loki2.example.com',
                'services': ['svc-b'],
            },
        },
    })

    container = Container(
        'my-container',
        can_connect=True,
        layers={'base': layer1, 'override': layer2},
    )

    plan1 = container.plan
    svc1_after = list(plan1.services['svc-a'].after)
    svc1_before = list(plan1.services['svc-a'].before)
    svc1_requires = list(plan1.services['svc-a'].requires)
    chk1_level = plan1.checks['chk-a'].level
    lt1_services = list(plan1.log_targets['lt-a'].services)

    plan2 = container.plan
    svc2_after = list(plan2.services['svc-a'].after)
    svc2_before = list(plan2.services['svc-a'].before)
    svc2_requires = list(plan2.services['svc-a'].requires)
    chk2_level = plan2.checks['chk-a'].level
    lt2_services = list(plan2.log_targets['lt-a'].services)

    # Service list fields must not accumulate duplicates.
    assert svc1_after == svc2_after
    assert svc1_before == svc2_before
    assert svc1_requires == svc2_requires

    # Check fields must be stable across accesses.
    assert chk1_level == chk2_level

    # Log target list fields must not accumulate duplicates.
    assert lt1_services == lt2_services

    # Also verify the original layer objects are not mutated.
    assert layer1.services['svc-a'].after == ['other']
    assert layer1.services['svc-a'].before == ['another']
    assert layer1.services['svc-a'].requires == ['dep']
    assert layer1.log_targets['lt-a'].services == ['svc-a']


def test_warning_on_non_empty_container():
    class MyCharm(CharmBase):
        def __init__(self, framework: Framework):
            super().__init__(framework)
            self.framework.observe(self.on.start, self._on_start)

        def _on_start(self, _: object):
            self.unit.get_container('mycontainer').push('/foo.txt', 'hello')

    ctx = Context(
        MyCharm,
        meta={'name': 'foo', 'containers': {'mycontainer': {}}},
    )
    container = Container(name='mycontainer', can_connect=True)
    state = State(containers={container})

    # First run populates the container root with a file.
    ctx.run(ctx.on.start(), state)

    # Second run should warn that the container root is non-empty.
    ctx.run(ctx.on.start(), state)

    assert any(
        'mycontainer' in line.message and 'non-empty' in line.message for line in ctx.juju_log
    )


def test_no_warning_on_empty_container():
    ctx = Context(
        CharmBase,
        meta={'name': 'foo', 'containers': {'mycontainer': {}}},
    )
    container = Container(name='mycontainer', can_connect=True)
    state = State(containers={container})

    # First run creates the container root.
    ctx.run(ctx.on.start(), state)

    # Second run should not warn since the container root is empty.
    ctx.run(ctx.on.start(), state)

    assert not any(
        'mycontainer' in line.message and 'non-empty' in line.message for line in ctx.juju_log
    )


def _crash_layer(on_failure: str | None = None) -> ops.pebble.Layer:
    service: ServiceDict = {
        'override': 'replace',
        'command': '/bin/false',
        'startup': 'enabled',
    }
    if on_failure is not None:
        service['on-failure'] = on_failure
    return ops.pebble.Layer({'services': {'svc': service}})


def test_service_fails_on_failure_ignore_yields_error_status():
    layer = _crash_layer(on_failure='ignore')
    container = Container(
        'foo',
        can_connect=True,
        layers={'base': layer},
        service_behaviours={ServiceBehaviour('svc', start=ServiceStart.FAILS)},
    )
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), State(containers={container})) as mgr:
        workload = mgr.charm.unit.get_container('foo')
        with pytest.raises(ops.pebble.ChangeError) as exc_info:
            workload.start('svc')
        assert 'will ignore' in exc_info.value.err
        assert workload.get_service('svc').current == ops.pebble.ServiceStatus.ERROR


@pytest.mark.parametrize('on_failure', (None, 'restart'))
def test_service_fails_default_on_failure_yields_backoff_string(on_failure: str | None):
    layer = _crash_layer(on_failure=on_failure)
    container = Container(
        'foo',
        can_connect=True,
        layers={'base': layer},
        service_behaviours={ServiceBehaviour('svc', start=ServiceStart.FAILS)},
    )
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), State(containers={container})) as mgr:
        workload = mgr.charm.unit.get_container('foo')
        with pytest.raises(ops.pebble.ChangeError) as exc_info:
            workload.start('svc')
        assert 'will restart' in exc_info.value.err
        current = workload.get_service('svc').current
        # 'backoff' has no ServiceStatus member, so real Pebble (and this mock)
        # reports the raw string.
        assert current == 'backoff'
        assert not isinstance(current, ops.pebble.ServiceStatus)


def test_service_fails_exec_error_yields_inactive():
    layer = ops.pebble.Layer({
        'services': {
            'svc': {
                'override': 'replace',
                'command': '/definitely/not/a/binary',
                'startup': 'enabled',
                'on-failure': 'ignore',
            }
        }
    })
    container = Container(
        'foo',
        can_connect=True,
        layers={'base': layer},
        service_behaviours={
            ServiceBehaviour(
                'svc', start=ServiceStart.FAILS, failure_mode=ServiceFailureMode.EXEC_ERROR
            )
        },
    )
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), State(containers={container})) as mgr:
        workload = mgr.charm.unit.get_container('foo')
        with pytest.raises(ops.pebble.ChangeError) as exc_info:
            workload.start('svc')
        assert (
            'fork/exec /definitely/not/a/binary: no such file or directory' in exc_info.value.err
        )
        assert workload.get_service('svc').current == ops.pebble.ServiceStatus.INACTIVE


def test_service_fails_change_error_shape():
    """The raised ChangeError has the error text, kind, summary and tasks Pebble gives."""
    layer = _crash_layer(on_failure='ignore')
    container = Container(
        'foo',
        can_connect=True,
        layers={'base': layer},
        service_behaviours={ServiceBehaviour('svc', start=ServiceStart.FAILS)},
    )
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), State(containers={container})) as mgr:
        workload = mgr.charm.unit.get_container('foo')
        with pytest.raises(ops.pebble.ChangeError) as exc_info:
            workload.start('svc')
        err = exc_info.value
        change = err.change

        assert err.err == (
            'cannot perform the following tasks:\n'
            '- Start service "svc" (service start attempt: exited quickly with code 1, '
            'will ignore)'
        )
        assert change.err == err.err
        assert change.kind == 'start'
        assert change.status == 'Error'
        assert change.ready is True
        assert change.spawn_time is not None
        assert change.ready_time is not None
        assert change.ready_time >= change.spawn_time

        assert len(change.tasks) == 1
        task = change.tasks[0]
        assert task.kind == 'start'
        assert task.status == 'Error'
        assert task.summary == 'Start service "svc"'
        assert task.progress.label == ''
        assert task.progress.done == 1
        assert task.progress.total == 1
        assert len(task.log) == 1
        # Pebble's task log timestamps are RFC 3339 in whole seconds.
        assert re.fullmatch(
            r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ ERROR service start attempt: '
            r'exited quickly with code 1, will ignore',
            task.log[0],
        )


def test_service_fails_exec_error_log_has_one_entry():
    layer = ops.pebble.Layer({
        'services': {
            'svc': {
                'override': 'replace',
                'command': '/definitely/not/a/binary',
                'startup': 'enabled',
            }
        }
    })
    container = Container(
        'foo',
        can_connect=True,
        layers={'base': layer},
        service_behaviours={
            ServiceBehaviour(
                'svc', start=ServiceStart.FAILS, failure_mode=ServiceFailureMode.EXEC_ERROR
            )
        },
    )
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), State(containers={container})) as mgr:
        workload = mgr.charm.unit.get_container('foo')
        with pytest.raises(ops.pebble.ChangeError) as exc_info:
            workload.start('svc')
        task = exc_info.value.change.tasks[0]
        assert len(task.log) == 1
        assert task.log[0].endswith(
            'ERROR cannot start service: fork/exec /definitely/not/a/binary: '
            'no such file or directory'
        )


@pytest.mark.parametrize('trigger_op', ('restart', 'replan'))
def test_service_fails_via_restart_and_replan(trigger_op: str):
    layer = _crash_layer(on_failure='ignore')
    container = Container(
        'foo',
        can_connect=True,
        layers={'base': layer},
        service_behaviours={ServiceBehaviour('svc', start=ServiceStart.FAILS)},
    )
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), State(containers={container})) as mgr:
        workload = mgr.charm.unit.get_container('foo')
        with pytest.raises(ops.pebble.ChangeError):
            if trigger_op == 'replan':
                workload.replan()
            else:
                workload.restart('svc')


def test_service_with_no_behaviour_still_runs():
    """A service with no declared ServiceBehaviour is unaffected (the RUNS default)."""
    layer = ops.pebble.Layer({
        'services': {
            'svc': {'override': 'replace', 'command': '/bin/true', 'startup': 'enabled'},
        }
    })
    container = Container('foo', can_connect=True, layers={'base': layer})
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), State(containers={container})) as mgr:
        workload = mgr.charm.unit.get_container('foo')
        workload.start('svc')
        assert workload.get_service('svc').current == ops.pebble.ServiceStatus.ACTIVE


def test_service_fails_mixed_batch_leaves_other_service_active():
    """One FAILS service in a multi-service start doesn't block the others."""
    layer = ops.pebble.Layer({
        'services': {
            'good': {'override': 'replace', 'command': '/bin/true', 'startup': 'enabled'},
            'bad': {
                'override': 'replace',
                'command': '/bin/false',
                'startup': 'enabled',
                'on-failure': 'ignore',
            },
        }
    })
    container = Container(
        'foo',
        can_connect=True,
        layers={'base': layer},
        service_behaviours={ServiceBehaviour('bad', start=ServiceStart.FAILS)},
    )
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), State(containers={container})) as mgr:
        workload = mgr.charm.unit.get_container('foo')
        with pytest.raises(ops.pebble.ChangeError):
            workload.start('good', 'bad')
        assert workload.get_service('good').current == ops.pebble.ServiceStatus.ACTIVE
        assert workload.get_service('bad').current == ops.pebble.ServiceStatus.ERROR


def test_service_fails_unsupported_on_failure_policy_raises():
    # Pebble doesn't accept failure-shutdown for on-failure.
    layer = _crash_layer(on_failure='failure-shutdown')
    container = Container(
        'foo',
        can_connect=True,
        layers={'base': layer},
        service_behaviours={ServiceBehaviour('svc', start=ServiceStart.FAILS)},
    )
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), State(containers={container})) as mgr:
        workload = mgr.charm.unit.get_container('foo')
        with pytest.raises(ValueError, match='not a valid Pebble on-failure action'):
            workload.start('svc')


@pytest.mark.parametrize('method', ['start', 'restart'])
def test_service_fails_unknown_service_names_the_action(method: str):
    container = Container(
        'foo',
        can_connect=True,
        layers={'base': _crash_layer()},
        service_behaviours={ServiceBehaviour('svc', start=ServiceStart.FAILS)},
    )
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), State(containers={container})) as mgr:
        workload = mgr.charm.unit.get_container('foo')
        with pytest.raises(ops.pebble.APIError) as exc_info:
            getattr(workload.pebble, f'{method}_services')(['svc', 'nope'])
        assert exc_info.value.code == 400
        assert exc_info.value.message == f'cannot {method} services: service nope does not exist'
        assert workload.get_service('svc').current == ops.pebble.ServiceStatus.INACTIVE


@pytest.mark.parametrize('method', ['start_services', 'restart_services'])
def test_service_fails_rejects_a_single_name(method: str):
    """A bare string is rejected before its characters are read as service names."""
    layer = ops.pebble.Layer({
        'services': {'x': {'override': 'replace', 'command': '/bin/false', 'startup': 'enabled'}}
    })
    container = Container(
        'foo',
        can_connect=True,
        layers={'base': layer},
        service_behaviours={ServiceBehaviour('x', start=ServiceStart.FAILS)},
    )
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), State(containers={container})) as mgr:
        client = mgr.charm.unit.get_container('foo').pebble
        with pytest.raises(TypeError, match='should take a list of names'):
            getattr(client, method)('x')


def test_container_services_keeps_an_unknown_status():
    container = Container(
        'foo',
        layers={'base': _crash_layer()},
        service_statuses={'svc': 'backoff'},
    )
    assert container.services['svc'].current == 'backoff'


@pytest.mark.parametrize('method', ['start', 'restart', 'replan'])
def test_service_fails_raises_connection_error_when_container_cannot_connect(method: str):
    container = Container(
        'foo',
        can_connect=False,
        layers={'base': _crash_layer()},
        service_behaviours={ServiceBehaviour('svc', start=ServiceStart.FAILS)},
    )
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), State(containers={container})) as mgr:
        workload = mgr.charm.unit.get_container('foo')
        with pytest.raises(ops.pebble.ConnectionError, match='can_connect=True'):
            if method == 'start':
                workload.start('svc')
            elif method == 'restart':
                workload.restart('svc')
            else:
                workload.replan()


def test_service_fails_replan_still_records_checks():
    layer = ops.pebble.Layer({
        'services': {
            'svc': {'override': 'replace', 'command': '/bin/false', 'startup': 'enabled'},
        },
        'checks': {'chk': {'override': 'replace', 'exec': {'command': 'true'}}},
    })
    container = Container(
        'foo',
        can_connect=True,
        layers={'base': layer},
        service_behaviours={ServiceBehaviour('svc', start=ServiceStart.FAILS)},
    )
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), State(containers={container})) as mgr:
        workload = mgr.charm.unit.get_container('foo')
        with pytest.raises(ops.pebble.ChangeError):
            workload.replan()
        state_out = mgr.run()
    assert {info.name for info in state_out.get_container('foo').check_infos} == {'chk'}


def test_replan_does_not_record_checks_when_container_cannot_connect():
    layer = ops.pebble.Layer({
        'services': {
            'svc': {'override': 'replace', 'command': '/bin/true', 'startup': 'enabled'},
        },
        'checks': {'chk': {'override': 'replace', 'exec': {'command': 'true'}}},
    })
    container = Container('foo', can_connect=False, layers={'base': layer})
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), State(containers={container})) as mgr:
        workload = mgr.charm.unit.get_container('foo')
        with pytest.raises(ops.pebble.ConnectionError):
            workload.replan()
        state_out = mgr.run()
    assert not state_out.get_container('foo').check_infos


def _two_service_layer() -> ops.pebble.Layer:
    return ops.pebble.Layer({
        'services': {
            'a': {'override': 'replace', 'command': '/bin/a', 'startup': 'enabled'},
            'b': {'override': 'replace', 'command': '/bin/b', 'startup': 'enabled'},
        },
    })


@pytest.mark.parametrize('status', [ops.pebble.ServiceStatus.ACTIVE, 'active'])
@pytest.mark.parametrize('method', ['start', 'replan', 'autostart'])
def test_service_fails_does_not_fire_for_running_service(
    method: str, status: ops.pebble.ServiceStatus | str
):
    active = ops.pebble.ServiceStatus.ACTIVE
    container = Container(
        'foo',
        can_connect=True,
        layers={'base': _two_service_layer()},
        service_statuses={'a': status, 'b': active},
        service_behaviours={ServiceBehaviour('a', start=ServiceStart.FAILS)},
    )
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), State(containers={container})) as mgr:
        workload = mgr.charm.unit.get_container('foo')
        if method == 'start':
            workload.start('a')
        elif method == 'replan':
            workload.replan()
        else:
            workload.autostart()
        state_out = mgr.run()
    assert state_out.get_container('foo').service_statuses == {'a': active, 'b': active}


def test_service_fails_only_fires_for_services_not_running():
    active = ops.pebble.ServiceStatus.ACTIVE
    container = Container(
        'foo',
        can_connect=True,
        layers={'base': _two_service_layer()},
        service_statuses={'a': active},
        service_behaviours={
            ServiceBehaviour('a', start=ServiceStart.FAILS),
            ServiceBehaviour('b', start=ServiceStart.FAILS),
        },
    )
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), State(containers={container})) as mgr:
        workload = mgr.charm.unit.get_container('foo')
        with pytest.raises(ops.pebble.ChangeError) as exc_info:
            workload.replan()
        assert '"b"' in exc_info.value.err
        assert '"a"' not in exc_info.value.err
        state_out = mgr.run()
    assert state_out.get_container('foo').service_statuses == {'a': active, 'b': 'backoff'}


def test_service_fails_restart_fires_for_running_service():
    container = Container(
        'foo',
        can_connect=True,
        layers={'base': _two_service_layer()},
        service_statuses={'a': ops.pebble.ServiceStatus.ACTIVE},
        service_behaviours={ServiceBehaviour('a', start=ServiceStart.FAILS)},
    )
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), State(containers={container})) as mgr:
        workload = mgr.charm.unit.get_container('foo')
        with pytest.raises(ops.pebble.ChangeError):
            workload.restart('a')
        state_out = mgr.run()
    assert state_out.get_container('foo').service_statuses['a'] == 'backoff'


@pytest.mark.parametrize(
    ('command', 'reason'),
    [
        (
            '"/opt/my app/run" --verbose',
            'fork/exec /opt/my app/run: no such file or directory',
        ),
        ('myapp --verbose', 'exec: "myapp": executable file not found in $PATH'),
    ],
)
def test_service_fails_exec_error_names_the_command(command: str, reason: str):
    layer = ops.pebble.Layer({
        'services': {'svc': {'override': 'replace', 'command': command, 'startup': 'enabled'}},
    })
    container = Container(
        'foo',
        can_connect=True,
        layers={'base': layer},
        service_behaviours={
            ServiceBehaviour(
                'svc', start=ServiceStart.FAILS, failure_mode=ServiceFailureMode.EXEC_ERROR
            )
        },
    )
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), State(containers={container})) as mgr:
        workload = mgr.charm.unit.get_container('foo')
        with pytest.raises(ops.pebble.ChangeError) as exc_info:
            workload.start('svc')
        assert f'cannot start service: {reason}' in exc_info.value.err


@pytest.mark.parametrize(
    'service',
    [
        {'override': 'replace'},
        {'override': 'replace', 'command': ''},
        {'override': 'replace', 'command': ' '},
    ],
)
def test_service_fails_exec_error_without_a_command_names_the_service(
    service: ops.pebble.ServiceDict,
):
    layer = ops.pebble.Layer({'services': {'svc': service}})
    container = Container(
        'foo',
        can_connect=True,
        layers={'base': layer},
        service_behaviours={
            ServiceBehaviour(
                'svc', start=ServiceStart.FAILS, failure_mode=ServiceFailureMode.EXEC_ERROR
            )
        },
    )
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), State(containers={container})) as mgr:
        workload = mgr.charm.unit.get_container('foo')
        with pytest.raises(ops.pebble.ChangeError) as exc_info:
            workload.start('svc')
        assert 'cannot start service: exec: "svc": executable file' in exc_info.value.err


def test_service_fails_change_can_be_looked_up():
    container = Container(
        'foo',
        can_connect=True,
        layers={'base': _crash_layer()},
        service_behaviours={ServiceBehaviour('svc', start=ServiceStart.FAILS)},
    )
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), State(containers={container})) as mgr:
        workload = mgr.charm.unit.get_container('foo')
        with pytest.raises(ops.pebble.ChangeError) as exc_info:
            workload.start('svc')
        change = workload.pebble.get_change(exc_info.value.change.id)
        assert change.status == 'Error'
        assert change.err == exc_info.value.err


def test_service_fails_autostart_raises_and_records_backoff():
    container = Container(
        'foo',
        can_connect=True,
        layers={'base': _crash_layer()},
        service_behaviours={ServiceBehaviour('svc', start=ServiceStart.FAILS)},
    )
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), State(containers={container})) as mgr:
        workload = mgr.charm.unit.get_container('foo')
        with pytest.raises(ops.pebble.ChangeError):
            workload.autostart()
        state_out = mgr.run()
    assert state_out.get_container('foo').service_statuses == {'svc': 'backoff'}


def _mixed_layer() -> ops.pebble.Layer:
    return ops.pebble.Layer({
        'services': {
            'ok1': {'override': 'replace', 'command': '/bin/sleep 1000', 'startup': 'enabled'},
            'ok2': {'override': 'replace', 'command': '/bin/sleep 1000', 'startup': 'enabled'},
            'fail': {
                'override': 'replace',
                'command': '/bin/false',
                'startup': 'enabled',
                'on-failure': 'ignore',
            },
        }
    })


def _mixed_container() -> Container:
    return Container(
        'foo',
        can_connect=True,
        layers={'base': _mixed_layer()},
        service_behaviours={ServiceBehaviour('fail', start=ServiceStart.FAILS)},
    )


@pytest.mark.parametrize(
    'op, expected_kind, expected_summary',
    [
        ('start', 'start', 'Start service "fail"'),
        ('restart', 'restart', 'Restart service "fail"'),
    ],
)
def test_service_fails_change_kind_follows_the_entry_point(
    op: str, expected_kind: str, expected_summary: str
):
    """The change kind is the entry point's, not always 'start'."""
    layer = ops.pebble.Layer({
        'services': {
            'fail': {
                'override': 'replace',
                'command': '/bin/false',
                'startup': 'enabled',
                'on-failure': 'ignore',
            },
        }
    })
    container = Container(
        'foo',
        can_connect=True,
        layers={'base': layer},
        service_behaviours={ServiceBehaviour('fail', start=ServiceStart.FAILS)},
    )
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), State(containers={container})) as mgr:
        workload = mgr.charm.unit.get_container('foo')
        trigger = workload.start if op == 'start' else workload.restart
        with pytest.raises(ops.pebble.ChangeError) as exc_info:
            trigger('fail')
        change = exc_info.value.change
        assert change.kind == expected_kind
        assert change.summary == expected_summary


def test_service_fails_restart_emits_a_done_stop_task_first():
    """A restart change carries a Done 'stop' task before 'start'."""
    layer = _crash_layer(on_failure='ignore')
    container = Container(
        'foo',
        can_connect=True,
        layers={'base': layer},
        service_behaviours={ServiceBehaviour('svc', start=ServiceStart.FAILS)},
    )
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), State(containers={container})) as mgr:
        workload = mgr.charm.unit.get_container('foo')
        with pytest.raises(ops.pebble.ChangeError) as exc_info:
            workload.restart('svc')
        tasks = exc_info.value.change.tasks
        assert [(t.kind, t.status) for t in tasks] == [('stop', 'Done'), ('start', 'Error')]
        assert tasks[0].summary == 'Stop service "svc"'


def test_service_fails_replan_uses_replan_kind():
    """A failing replan raises with kind='replan'."""
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), State(containers={_mixed_container()})) as mgr:
        workload = mgr.charm.unit.get_container('foo')
        with pytest.raises(ops.pebble.ChangeError) as exc_info:
            workload.replan()
        change = exc_info.value.change
        assert change.kind == 'replan'
        assert change.summary == 'Replan service "fail" and 2 more'


def test_service_fails_multi_service_summary_counts_all_requested():
    """The summary counts every requested service, and the tasks are in name order."""
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), State(containers={_mixed_container()})) as mgr:
        workload = mgr.charm.unit.get_container('foo')
        with pytest.raises(ops.pebble.ChangeError) as exc_info:
            workload.start('ok1', 'fail', 'ok2')
        change = exc_info.value.change
        assert change.summary == 'Start service "ok1" and 2 more'
        # A Done task per service that did start, interleaved alphabetically
        # with the failure rather than grouped after it.
        assert [(t.summary, t.status) for t in change.tasks] == [
            ('Start service "fail"', 'Error'),
            ('Start service "ok1"', 'Done'),
            ('Start service "ok2"', 'Done'),
        ]


def test_service_fails_summary_leading_name_by_entry_point():
    """The summary's leading name depends on the entry point.

    start and restart lead with the first requested name, autostart and replan
    with the first in start order.
    """
    layer = ops.pebble.Layer({
        'services': {
            'foxtrot': {'override': 'replace', 'command': '/bin/sleep 1000', 'startup': 'enabled'},
            'delta': {
                'override': 'replace',
                'command': '/bin/false',
                'startup': 'enabled',
                'on-failure': 'ignore',
            },
            'mike': {'override': 'replace', 'command': '/bin/sleep 1000', 'startup': 'enabled'},
        }
    })
    container = Container(
        'foo',
        can_connect=True,
        layers={'base': layer},
        service_behaviours={ServiceBehaviour('delta', start=ServiceStart.FAILS)},
    )
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), State(containers={container})) as mgr:
        workload = mgr.charm.unit.get_container('foo')
        with pytest.raises(ops.pebble.ChangeError) as exc_info:
            workload.start('mike', 'foxtrot', 'delta')
        assert exc_info.value.change.summary == 'Start service "mike" and 2 more'

    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), State(containers={container})) as mgr:
        workload = mgr.charm.unit.get_container('foo')
        with pytest.raises(ops.pebble.ChangeError) as exc_info:
            workload.autostart()
        assert exc_info.value.change.summary == 'Autostart service "delta" and 2 more'


def test_service_fails_restart_groups_all_stops_before_all_starts():
    """A multi-service restart's tasks are grouped, not interleaved per service."""
    layer = ops.pebble.Layer({
        'services': {
            'foxtrot': {'override': 'replace', 'command': '/bin/sleep 1000', 'startup': 'enabled'},
            'delta': {
                'override': 'replace',
                'command': '/bin/false',
                'startup': 'enabled',
                'on-failure': 'ignore',
            },
            'mike': {'override': 'replace', 'command': '/bin/sleep 1000', 'startup': 'enabled'},
        }
    })
    container = Container(
        'foo',
        can_connect=True,
        layers={'base': layer},
        service_behaviours={ServiceBehaviour('delta', start=ServiceStart.FAILS)},
    )
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), State(containers={container})) as mgr:
        workload = mgr.charm.unit.get_container('foo')
        with pytest.raises(ops.pebble.ChangeError) as exc_info:
            workload.restart('mike', 'foxtrot', 'delta')
        tasks = exc_info.value.change.tasks
        assert [(t.kind, t.summary, t.status) for t in tasks] == [
            ('stop', 'Stop service "delta"', 'Done'),
            ('stop', 'Stop service "foxtrot"', 'Done'),
            ('stop', 'Stop service "mike"', 'Done'),
            ('start', 'Start service "delta"', 'Error'),
            ('start', 'Start service "foxtrot"', 'Done'),
            ('start', 'Start service "mike"', 'Done'),
        ]


def test_service_fails_autostart_multiple_failures():
    """autostart with two failing services -- both get a bullet, both get a status."""
    layer = ops.pebble.Layer({
        'services': {
            'alpha': {'override': 'replace', 'command': '/bin/sleep 1000', 'startup': 'enabled'},
            'bravo': {
                'override': 'replace',
                'command': '/bin/false',
                'startup': 'enabled',
                'on-failure': 'ignore',
            },
            'charlie': {'override': 'replace', 'command': '/bin/sleep 1000', 'startup': 'enabled'},
            'delta': {
                'override': 'replace',
                'command': '/bin/false',
                'startup': 'enabled',
                'on-failure': 'ignore',
            },
        }
    })
    container = Container(
        'foo',
        can_connect=True,
        layers={'base': layer},
        service_behaviours={
            ServiceBehaviour('bravo', start=ServiceStart.FAILS),
            ServiceBehaviour('delta', start=ServiceStart.FAILS),
        },
    )
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), State(containers={container})) as mgr:
        workload = mgr.charm.unit.get_container('foo')
        with pytest.raises(ops.pebble.ChangeError) as exc_info:
            workload.autostart()
        change = exc_info.value.change
        assert change.summary == 'Autostart service "alpha" and 3 more'
        assert [(t.summary, t.status) for t in change.tasks] == [
            ('Start service "alpha"', 'Done'),
            ('Start service "bravo"', 'Error'),
            ('Start service "charlie"', 'Done'),
            ('Start service "delta"', 'Error'),
        ]
        assert exc_info.value.err == (
            'cannot perform the following tasks:\n'
            '- Start service "bravo" '
            '(service start attempt: exited quickly with code 1, will ignore)\n'
            '- Start service "delta" '
            '(service start attempt: exited quickly with code 1, will ignore)'
        )
        assert workload.get_service('alpha').current == ops.pebble.ServiceStatus.ACTIVE
        assert workload.get_service('bravo').current == ops.pebble.ServiceStatus.ERROR
        assert workload.get_service('charlie').current == ops.pebble.ServiceStatus.ACTIVE
        assert workload.get_service('delta').current == ops.pebble.ServiceStatus.ERROR


def test_service_fails_running_service_still_gets_a_task():
    container = Container(
        'foo',
        can_connect=True,
        layers={'base': _mixed_layer()},
        service_statuses={'ok1': ops.pebble.ServiceStatus.ACTIVE},
        service_behaviours={ServiceBehaviour('fail', start=ServiceStart.FAILS)},
    )
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), State(containers={container})) as mgr:
        workload = mgr.charm.unit.get_container('foo')
        with pytest.raises(ops.pebble.ChangeError) as exc_info:
            workload.start('ok1', 'fail')
        change = exc_info.value.change
        assert change.summary == 'Start service "ok1" and 1 more'
        assert [(t.summary, t.status) for t in change.tasks] == [
            ('Start service "fail"', 'Error'),
            ('Start service "ok1"', 'Done'),
        ]
        # Pebble logs that the running service was already started.
        assert len(change.tasks[1].log) == 1
        assert change.tasks[1].log[0].endswith(' INFO Service "ok1" already started.')


def test_service_fails_repeated_name_gets_one_task():
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), State(containers={_mixed_container()})) as mgr:
        workload = mgr.charm.unit.get_container('foo')
        with pytest.raises(ops.pebble.ChangeError) as exc_info:
            workload.start('ok1', 'fail', 'fail')
        change = exc_info.value.change
        assert change.summary == 'Start service "ok1" and 1 more'
        assert [(t.summary, t.status) for t in change.tasks] == [
            ('Start service "fail"', 'Error'),
            ('Start service "ok1"', 'Done'),
        ]


@pytest.mark.parametrize('method', ['get_plan', 'exec'])
def test_pebble_call_raises_connection_error_when_container_cannot_connect(method: str):
    layer = ops.pebble.Layer({
        'services': {'svc': {'override': 'replace', 'command': '/bin/true'}},
    })
    container = Container(
        'foo',
        can_connect=False,
        layers={'base': layer},
        execs={Exec(['ls'], stdout='x')},
    )
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), State(containers={container})) as mgr:
        workload = mgr.charm.unit.get_container('foo')
        with pytest.raises(ops.pebble.ConnectionError, match='can_connect=True'):
            if method == 'get_plan':
                workload.get_plan()
            else:
                workload.exec(['ls']).wait_output()


def _start_via(workload: ops.Container, op: str) -> None:
    if op == 'start':
        workload.start('svc')
    elif op == 'restart':
        workload.restart('svc')
    elif op == 'replan':
        workload.replan()
    else:
        workload.autostart()


@pytest.mark.parametrize('op', ['start', 'restart', 'replan', 'autostart'])
@pytest.mark.parametrize('on_failure', ['shutdown', 'success-shutdown'])
def test_service_fails_with_shutdown_policy_makes_container_unreachable(op: str, on_failure: str):
    """The start fails as usual, and then Pebble is gone for the rest of the run."""
    container = Container(
        'foo',
        can_connect=True,
        layers={'base': _crash_layer(on_failure=on_failure)},
        service_behaviours={ServiceBehaviour('svc', start=ServiceStart.FAILS)},
    )
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), State(containers={container})) as mgr:
        workload = mgr.charm.unit.get_container('foo')
        with pytest.raises(ops.pebble.ChangeError) as exc_info:
            _start_via(workload, op)
        assert (
            f'service start attempt: exited quickly with code 1, will {on_failure}'
            in exc_info.value.err
        )
        assert not workload.can_connect()
        with pytest.raises(ops.pebble.ConnectionError):
            workload.get_services()
        state_out = mgr.run()
    container_out = state_out.get_container('foo')
    assert not container_out.can_connect
    # Pebble leaves the service exited, not in backoff.
    assert container_out.service_statuses['svc'] == ops.pebble.ServiceStatus.ERROR


def test_service_fails_exec_error_with_shutdown_policy_leaves_container_reachable():
    """A command that can't be exec'd never exits, so the policy never applies."""
    container = Container(
        'foo',
        can_connect=True,
        layers={'base': _crash_layer(on_failure='shutdown')},
        service_behaviours={
            ServiceBehaviour(
                'svc',
                start=ServiceStart.FAILS,
                failure_mode=ServiceFailureMode.EXEC_ERROR,
            )
        },
    )
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), State(containers={container})) as mgr:
        workload = mgr.charm.unit.get_container('foo')
        with pytest.raises(ops.pebble.ChangeError):
            workload.start('svc')
        assert workload.get_service('svc').current == ops.pebble.ServiceStatus.INACTIVE
        state_out = mgr.run()
    assert state_out.get_container('foo').can_connect


class CatchesChangeErrorCharm(ops.CharmBase):
    def __init__(self, framework: ops.Framework):
        super().__init__(framework)
        framework.observe(self.on['foo'].pebble_ready, self._on_pebble_ready)
        self.errors: list[type[Exception]] = []

    def _on_pebble_ready(self, event: ops.PebbleReadyEvent):
        try:
            event.workload.start('svc')
        except ops.pebble.ChangeError as e:
            self.errors.append(type(e))
        try:
            event.workload.get_services()
        except ops.pebble.ConnectionError as e:
            self.errors.append(type(e))


def test_service_shutdown_charm_catches_change_error_then_gets_connection_error():
    container = Container(
        'foo',
        can_connect=True,
        layers={'base': _crash_layer(on_failure='shutdown')},
        service_behaviours={ServiceBehaviour('svc', start=ServiceStart.FAILS)},
    )
    ctx = Context(CatchesChangeErrorCharm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.pebble_ready(container), State(containers={container})) as mgr:
        state_out = mgr.run()
        assert mgr.charm.errors == [ops.pebble.ChangeError, ops.pebble.ConnectionError]
    assert not state_out.get_container('foo').can_connect


def test_service_shutdown_further_starts_raise_connection_error():
    """A start that would itself fail reports the lost connection instead."""
    container = Container(
        'foo',
        can_connect=True,
        layers={'base': _crash_layer(on_failure='shutdown')},
        service_behaviours={ServiceBehaviour('svc', start=ServiceStart.FAILS)},
    )
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), State(containers={container})) as mgr:
        workload = mgr.charm.unit.get_container('foo')
        with pytest.raises(ops.pebble.ChangeError):
            workload.start('svc')
        with pytest.raises(ops.pebble.ConnectionError):
            workload.start('svc')


def test_get_plan_raises_connection_error_after_shutdown():
    container = Container(
        'foo',
        can_connect=True,
        layers={'base': _crash_layer(on_failure='shutdown')},
        service_behaviours={ServiceBehaviour('svc', start=ServiceStart.FAILS)},
    )
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), State(containers={container})) as mgr:
        workload = mgr.charm.unit.get_container('foo')
        assert 'svc' in workload.get_plan().services
        with pytest.raises(ops.pebble.ChangeError):
            workload.start('svc')
        with pytest.raises(ops.pebble.ConnectionError):
            workload.get_plan()


@pytest.mark.parametrize('on_failure', ['shutdown', 'success-shutdown'])
def test_connection_error_after_shutdown_names_the_service(on_failure: str):
    container = Container(
        'foo',
        can_connect=True,
        layers={'base': _crash_layer(on_failure=on_failure)},
        service_behaviours={ServiceBehaviour('svc', start=ServiceStart.FAILS)},
    )
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), State(containers={container})) as mgr:
        workload = mgr.charm.unit.get_container('foo')
        with pytest.raises(ops.pebble.ChangeError):
            workload.start('svc')
        with pytest.raises(ops.pebble.ConnectionError) as exc_info:
            workload.get_services()
    assert str(exc_info.value) == (
        f'Cannot connect to Pebble: it shut down after service "svc" '
        f'failed to start (on-failure: {on_failure})'
    )


@pytest.mark.parametrize(
    'ok_status',
    [ops.pebble.ServiceStatus.ACTIVE, 'active'],
    ids=['enum', 'string'],
)
def test_service_shutdown_stops_the_running_services(ok_status: ops.pebble.ServiceStatus | str):
    layer = ops.pebble.Layer({
        'services': {
            'ok': {'override': 'replace', 'command': '/bin/sleep 1000', 'startup': 'enabled'},
            'svc': {
                'override': 'replace',
                'command': '/bin/false',
                'startup': 'enabled',
                'on-failure': 'shutdown',
            },
        }
    })
    container = Container(
        'foo',
        can_connect=True,
        layers={'base': layer},
        service_statuses={'ok': ok_status},
        service_behaviours={ServiceBehaviour('svc', start=ServiceStart.FAILS)},
    )
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), State(containers={container})) as mgr:
        workload = mgr.charm.unit.get_container('foo')
        with pytest.raises(ops.pebble.ChangeError):
            workload.start('svc')
        state_out = mgr.run()
    assert state_out.get_container('foo').service_statuses == {
        'ok': ops.pebble.ServiceStatus.INACTIVE,
        'svc': ops.pebble.ServiceStatus.ERROR,
    }


def test_service_shutdown_stops_a_service_that_fails_in_the_same_batch():
    layer = ops.pebble.Layer({
        'services': {
            'b': {'override': 'replace', 'command': '/bin/false', 'startup': 'enabled'},
            'svc': {
                'override': 'replace',
                'command': '/bin/false',
                'startup': 'enabled',
                'on-failure': 'shutdown',
            },
        }
    })
    container = Container(
        'foo',
        can_connect=True,
        layers={'base': layer},
        service_behaviours={
            ServiceBehaviour('b', start=ServiceStart.FAILS),
            ServiceBehaviour('svc', start=ServiceStart.FAILS),
        },
    )
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), State(containers={container})) as mgr:
        workload = mgr.charm.unit.get_container('foo')
        with pytest.raises(ops.pebble.ChangeError):
            workload.start('b', 'svc')
        state_out = mgr.run()
    # Pebble puts b in backoff, then stops it when it shuts down.
    assert state_out.get_container('foo').service_statuses == {
        'b': ops.pebble.ServiceStatus.INACTIVE,
        'svc': ops.pebble.ServiceStatus.ERROR,
    }


def test_service_shutdown_stops_a_service_in_backoff():
    layer = ops.pebble.Layer({
        'services': {
            'b': {'override': 'replace', 'command': '/bin/false', 'startup': 'enabled'},
            'svc': {
                'override': 'replace',
                'command': '/bin/false',
                'startup': 'enabled',
                'on-failure': 'shutdown',
            },
        }
    })
    container = Container(
        'foo',
        can_connect=True,
        layers={'base': layer},
        service_statuses={'b': 'backoff'},
        service_behaviours={ServiceBehaviour('svc', start=ServiceStart.FAILS)},
    )
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), State(containers={container})) as mgr:
        workload = mgr.charm.unit.get_container('foo')
        with pytest.raises(ops.pebble.ChangeError):
            workload.start('svc')
        state_out = mgr.run()
    assert state_out.get_container('foo').service_statuses == {
        'b': ops.pebble.ServiceStatus.INACTIVE,
        'svc': ops.pebble.ServiceStatus.ERROR,
    }


def _exit_layer(on_success: str | None = None, on_failure: str | None = None) -> ops.pebble.Layer:
    service: ServiceDict = {
        'override': 'replace',
        'command': "sh -c 'sleep 1000'",
        'startup': 'enabled',
    }
    if on_success is not None:
        service['on-success'] = on_success
    if on_failure is not None:
        service['on-failure'] = on_failure
    return ops.pebble.Layer({'services': {'svc': service}})


@pytest.mark.parametrize(
    'exit_code, on_success, on_failure, expected',
    [
        (1, None, 'ignore', ops.pebble.ServiceStatus.ERROR),
        (1, None, None, 'backoff'),
        (1, None, 'restart', 'backoff'),
        (0, 'ignore', None, ops.pebble.ServiceStatus.INACTIVE),
        (0, None, None, 'backoff'),
        (0, 'restart', None, 'backoff'),
    ],
)
def test_service_exits_status_by_exit_code_and_policy(
    exit_code: int,
    on_success: str | None,
    on_failure: str | None,
    expected: ops.pebble.ServiceStatus | str,
):
    """The resulting status follows the exit code and the matching policy."""
    layer = _exit_layer(on_success=on_success, on_failure=on_failure)
    container = Container(
        'foo',
        can_connect=True,
        layers={'base': layer},
        service_behaviours={
            ServiceBehaviour('svc', start=ServiceStart.EXITS, exit_code=exit_code)
        },
    )
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), State(containers={container})) as mgr:
        workload = mgr.charm.unit.get_container('foo')
        # Unlike FAILS, the call succeeds.
        workload.start('svc')
        assert workload.get_service('svc').current == expected
        state_out = mgr.run()
    assert state_out.get_container('foo').service_statuses['svc'] == expected


@pytest.mark.parametrize('op', ['start', 'restart', 'replan', 'autostart'])
def test_service_exits_all_entry_points_succeed(op: str):
    """EXITS never raises ChangeError, whichever call starts the service."""
    container = Container(
        'foo',
        can_connect=True,
        layers={'base': _exit_layer(on_failure='ignore')},
        service_behaviours={ServiceBehaviour('svc', start=ServiceStart.EXITS)},
    )
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), State(containers={container})) as mgr:
        workload = mgr.charm.unit.get_container('foo')
        _start_via(workload, op)
        assert workload.get_service('svc').current == ops.pebble.ServiceStatus.ERROR


def test_service_exits_unsupported_on_success_policy_raises():
    """An on-success value Pebble doesn't accept raises ValueError, like FAILS."""
    # Pebble doesn't accept success-shutdown for on-success.
    layer = _exit_layer(on_success='success-shutdown')
    container = Container(
        'foo',
        can_connect=True,
        layers={'base': layer},
        service_behaviours={ServiceBehaviour('svc', start=ServiceStart.EXITS, exit_code=0)},
    )
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), State(containers={container})) as mgr:
        workload = mgr.charm.unit.get_container('foo')
        with pytest.raises(ValueError, match='not a valid Pebble on-success action'):
            workload.start('svc')


def test_service_exits_mixed_with_fails_and_runs():
    """Each service's outcome is its own.

    One start() call asks for a RUNS, a FAILS, and an EXITS service. The FAILS
    one makes the call raise ChangeError, but the EXITS one still ends up in
    its own post-exit status rather than ACTIVE.
    """
    layer = ops.pebble.Layer({
        'services': {
            'healthy': {'override': 'replace', 'command': '/bin/sleep 1000', 'startup': 'enabled'},
            'crashy': {
                'override': 'replace',
                'command': '/bin/false',
                'startup': 'enabled',
                'on-failure': 'ignore',
            },
            'exity': {
                'override': 'replace',
                'command': "sh -c 'sleep 1000'",
                'startup': 'enabled',
                'on-failure': 'ignore',
            },
        }
    })
    container = Container(
        'foo',
        can_connect=True,
        layers={'base': layer},
        service_behaviours={
            ServiceBehaviour('crashy', start=ServiceStart.FAILS),
            ServiceBehaviour('exity', start=ServiceStart.EXITS),
        },
    )
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), State(containers={container})) as mgr:
        workload = mgr.charm.unit.get_container('foo')
        with pytest.raises(ops.pebble.ChangeError):
            workload.start('healthy', 'crashy', 'exity')
        assert workload.get_service('healthy').current == ops.pebble.ServiceStatus.ACTIVE
        assert workload.get_service('crashy').current == ops.pebble.ServiceStatus.ERROR
        assert workload.get_service('exity').current == ops.pebble.ServiceStatus.ERROR


@pytest.mark.parametrize('op', ['start', 'restart', 'replan', 'autostart'])
@pytest.mark.parametrize(
    'exit_code, on_success, on_failure',
    [
        (1, None, 'shutdown'),
        (1, None, 'success-shutdown'),
        (0, 'shutdown', None),
        (0, 'failure-shutdown', None),
    ],
)
def test_service_exits_with_shutdown_policy_makes_container_unreachable(
    op: str,
    exit_code: int,
    on_success: str | None,
    on_failure: str | None,
):
    """The start succeeds, and then Pebble is gone for the rest of the run."""
    container = Container(
        'foo',
        can_connect=True,
        layers={'base': _exit_layer(on_success=on_success, on_failure=on_failure)},
        service_behaviours={
            ServiceBehaviour('svc', start=ServiceStart.EXITS, exit_code=exit_code)
        },
    )
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), State(containers={container})) as mgr:
        workload = mgr.charm.unit.get_container('foo')
        _start_via(workload, op)
        assert not workload.can_connect()
        with pytest.raises(ops.pebble.ConnectionError):
            workload.get_service('svc')
        state_out = mgr.run()
    container_out = state_out.get_container('foo')
    assert not container_out.can_connect
    assert container_out.service_statuses['svc'] == ops.pebble.ServiceStatus.ERROR


@pytest.mark.parametrize(
    'exit_code, on_success, on_failure',
    [
        (1, 'shutdown', 'ignore'),
        (0, 'ignore', 'shutdown'),
    ],
)
def test_service_exits_shutdown_policy_for_the_other_exit_code_is_not_used(
    exit_code: int,
    on_success: str,
    on_failure: str,
):
    """Only the policy for the declared exit code applies."""
    container = Container(
        'foo',
        can_connect=True,
        layers={'base': _exit_layer(on_success=on_success, on_failure=on_failure)},
        service_behaviours={
            ServiceBehaviour('svc', start=ServiceStart.EXITS, exit_code=exit_code)
        },
    )
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), State(containers={container})) as mgr:
        workload = mgr.charm.unit.get_container('foo')
        workload.start('svc')
        assert workload.can_connect()
        state_out = mgr.run()
    assert state_out.get_container('foo').can_connect


@pytest.mark.parametrize(
    'exit_code, on_success, on_failure, policy',
    [
        (1, None, 'shutdown', 'on-failure: shutdown'),
        (0, 'failure-shutdown', None, 'on-success: failure-shutdown'),
    ],
)
def test_connection_error_after_exit_shutdown_names_the_service(
    exit_code: int,
    on_success: str | None,
    on_failure: str | None,
    policy: str,
):
    container = Container(
        'foo',
        can_connect=True,
        layers={'base': _exit_layer(on_success=on_success, on_failure=on_failure)},
        service_behaviours={
            ServiceBehaviour('svc', start=ServiceStart.EXITS, exit_code=exit_code)
        },
    )
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), State(containers={container})) as mgr:
        workload = mgr.charm.unit.get_container('foo')
        workload.start('svc')
        with pytest.raises(ops.pebble.ConnectionError) as exc_info:
            workload.get_services()
    assert str(exc_info.value) == (
        f'Cannot connect to Pebble: it shut down after service "svc" exited ({policy})'
    )


@pytest.mark.parametrize(
    'exit_code, on_success, on_failure, verb, expected',
    [
        (0, 'ignore', None, 'ignore', ops.pebble.ServiceStatus.INACTIVE),
        (0, None, 'ignore', 'restart', 'backoff'),
        (0, 'restart', None, 'restart', 'backoff'),
        (42, None, 'ignore', 'ignore', ops.pebble.ServiceStatus.ERROR),
    ],
)
def test_service_fails_policy_follows_the_exit_code(
    exit_code: int,
    on_success: str | None,
    on_failure: str | None,
    verb: str,
    expected: ops.pebble.ServiceStatus | str,
):
    """A quick exit with code 0 fails the start, but Pebble applies on-success."""
    container = Container(
        'foo',
        can_connect=True,
        layers={'base': _exit_layer(on_success=on_success, on_failure=on_failure)},
        service_behaviours={
            ServiceBehaviour('svc', start=ServiceStart.FAILS, exit_code=exit_code)
        },
    )
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), State(containers={container})) as mgr:
        workload = mgr.charm.unit.get_container('foo')
        with pytest.raises(ops.pebble.ChangeError) as exc_info:
            workload.start('svc')
        assert f'exited quickly with code {exit_code}, will {verb}' in exc_info.value.err
        assert workload.get_service('svc').current == expected


@pytest.mark.parametrize('on_success', ['shutdown', 'failure-shutdown'])
def test_service_fails_cleanly_with_on_success_shutdown(on_success: str):
    container = Container(
        'foo',
        can_connect=True,
        layers={'base': _exit_layer(on_success=on_success, on_failure='ignore')},
        service_behaviours={ServiceBehaviour('svc', start=ServiceStart.FAILS, exit_code=0)},
    )
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), State(containers={container})) as mgr:
        workload = mgr.charm.unit.get_container('foo')
        with pytest.raises(ops.pebble.ChangeError):
            workload.start('svc')
        with pytest.raises(ops.pebble.ConnectionError) as exc_info:
            workload.get_services()
        state_out = mgr.run()
    assert str(exc_info.value) == (
        'Cannot connect to Pebble: it shut down after service "svc" failed to start '
        f'(on-success: {on_success})'
    )
    assert not state_out.get_container('foo').can_connect


@pytest.mark.parametrize(
    'op, expected',
    [
        ('start', ops.pebble.ServiceStatus.ACTIVE),
        ('replan', ops.pebble.ServiceStatus.ACTIVE),
        ('autostart', ops.pebble.ServiceStatus.ACTIVE),
        ('restart', ops.pebble.ServiceStatus.ERROR),
    ],
)
def test_service_exits_already_running_only_exits_when_restarted(
    op: str, expected: ops.pebble.ServiceStatus
):
    """Pebble leaves a running service alone, except for a restart."""
    container = Container(
        'foo',
        can_connect=True,
        layers={'base': _exit_layer(on_failure='ignore')},
        service_statuses={'svc': ops.pebble.ServiceStatus.ACTIVE},
        service_behaviours={ServiceBehaviour('svc', start=ServiceStart.EXITS)},
    )
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), State(containers={container})) as mgr:
        workload = mgr.charm.unit.get_container('foo')
        _start_via(workload, op)
        state_out = mgr.run()
    assert state_out.get_container('foo').service_statuses['svc'] == expected


def test_service_exits_already_running_does_not_shut_pebble_down_on_start():
    container = Container(
        'foo',
        can_connect=True,
        layers={'base': _exit_layer(on_failure='shutdown')},
        service_statuses={'svc': ops.pebble.ServiceStatus.ACTIVE},
        service_behaviours={ServiceBehaviour('svc', start=ServiceStart.EXITS)},
    )
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), State(containers={container})) as mgr:
        workload = mgr.charm.unit.get_container('foo')
        workload.start('svc')
        assert workload.get_service('svc').current == ops.pebble.ServiceStatus.ACTIVE
        state_out = mgr.run()
    assert state_out.get_container('foo').can_connect


class NotifyingStartCharm(ops.CharmBase):
    """Drives one Pebble entry point, then records what the container reports."""

    entry_point = 'start'
    services: tuple[str, ...] = ('myapp',)
    seen: list[ops.pebble.Notice]
    errors: list[ops.pebble.ChangeError]

    def __init__(self, framework: ops.Framework):
        super().__init__(framework)
        framework.observe(self.on.config_changed, self._on_config_changed)

    def _on_config_changed(self, _: ops.EventBase):
        container = self.unit.get_container('foo')
        try:
            if self.entry_point == 'start':
                container.start(*self.services)
            elif self.entry_point == 'restart':
                container.restart(*self.services)
            elif self.entry_point == 'replan':
                container.replan()
            else:
                container.autostart()
        except ops.pebble.ChangeError as e:
            NotifyingStartCharm.errors.append(e)
        # Scenario runs a subclass of the charm, so mutate rather than assign.
        NotifyingStartCharm.seen.extend(container.pebble.get_notices())


NOTICE_LAYER = ops.pebble.Layer({
    'services': {
        'myapp': {'override': 'replace', 'command': '/bin/sleep 1000', 'startup': 'enabled'},
        'other': {'override': 'replace', 'command': '/bin/sleep 1000', 'startup': 'enabled'},
    }
})


def _notice_state(
    behaviours: set[ServiceBehaviour],
    entry_point: str = 'start',
    services: tuple[str, ...] = ('myapp',),
    running: tuple[str, ...] = (),
) -> tuple[Context[NotifyingStartCharm], State]:
    NotifyingStartCharm.seen = []
    NotifyingStartCharm.errors = []
    NotifyingStartCharm.entry_point = entry_point
    NotifyingStartCharm.services = services
    ctx = Context(NotifyingStartCharm, meta={'name': 'foo', 'containers': {'foo': {}}})
    container = Container(
        'foo',
        can_connect=True,
        layers={'layer1': NOTICE_LAYER},
        service_behaviours=frozenset(behaviours),
        service_statuses={name: ops.pebble.ServiceStatus.ACTIVE for name in running},
    )
    return ctx, State(containers={container})


@pytest.mark.parametrize('entry_point', ['start', 'restart', 'replan', 'autostart'])
def test_service_notice_emitted_when_the_service_starts(entry_point: str):
    """Every entry point that starts the service records its declared notices."""
    ctx, state = _notice_state(
        behaviours={ServiceBehaviour('myapp', emits=[Notice('example.com/started')])},
        entry_point=entry_point,
    )
    state_out = ctx.run(ctx.on.config_changed(), state=state)
    assert [notice.key for notice in NotifyingStartCharm.seen] == ['example.com/started']
    # And it is in the output state, which is what lets the next run use it.
    assert [notice.key for notice in state_out.get_container('foo').notices] == [
        'example.com/started'
    ]
    # One start is one occurrence, whichever entry point did it.
    assert [notice.occurrences for notice in state_out.get_container('foo').notices] == [1]


@pytest.mark.parametrize(
    'entry_point, occurrences',
    [('start', []), ('replan', []), ('autostart', []), ('restart', [1])],
)
def test_service_already_running_emits_only_when_restarted(
    entry_point: str, occurrences: list[int]
):
    """Pebble leaves a running service alone, except for a restart."""
    ctx, state = _notice_state(
        behaviours={ServiceBehaviour('myapp', emits=[Notice('example.com/started')])},
        entry_point=entry_point,
        running=('myapp',),
    )
    state_out = ctx.run(ctx.on.config_changed(), state=state)
    assert [notice.occurrences for notice in state_out.get_container('foo').notices] == (
        occurrences
    )


@pytest.mark.parametrize('entry_point', ['start', 'restart'])
def test_service_named_twice_emits_once(entry_point: str):
    """Pebble starts a service once, however many times the request names it."""
    ctx, state = _notice_state(
        behaviours={ServiceBehaviour('myapp', emits=[Notice('example.com/started')])},
        entry_point=entry_point,
        services=('myapp', 'myapp'),
    )
    state_out = ctx.run(ctx.on.config_changed(), state=state)
    assert [notice.occurrences for notice in state_out.get_container('foo').notices] == [1]


def test_service_notice_carries_its_type_and_data():
    ctx, state = _notice_state(
        behaviours={
            ServiceBehaviour(
                'myapp',
                emits=[Notice('example.com/started', last_data={'version': '2'})],
            )
        },
    )
    state_out = ctx.run(ctx.on.config_changed(), state=state)
    (notice,) = state_out.get_container('foo').notices
    assert notice.type == ops.pebble.NoticeType.CUSTOM
    assert notice.last_data == {'version': '2'}
    # Pebble assigns the ID and the timestamps, so they are not the declared ones.
    assert notice.occurrences == 1


def test_service_notice_repeats_rather_than_duplicating():
    """Restarting a service gives one notice with two occurrences, as Pebble does."""
    # A restart, because starting a service that's already running does nothing.
    ctx, state = _notice_state(
        behaviours={ServiceBehaviour('myapp', emits=[Notice('example.com/started')])},
        entry_point='restart',
    )
    state_out = ctx.run(ctx.on.config_changed(), state=state)
    state_out = ctx.run(ctx.on.config_changed(), state=state_out)
    (notice,) = state_out.get_container('foo').notices
    assert notice.occurrences == 2


@pytest.mark.parametrize('notice_type', [ops.pebble.NoticeType.CHANGE_UPDATE, 'bogus'])
def test_service_emits_only_custom_notices(notice_type: ops.pebble.NoticeType | str):
    """A workload can only send custom notices, so the behaviour rejects any other type."""
    with pytest.raises(StateValidationError, match='custom notices'):
        ServiceBehaviour('myapp', emits=[Notice('example.com/started', type=notice_type)])


def test_failing_service_emits_nothing():
    """A service that never starts can't have notified anything."""
    ctx, state = _notice_state(
        behaviours={
            ServiceBehaviour(
                'myapp',
                start=ServiceStart.FAILS,
                emits=[Notice('example.com/started')],
            )
        },
    )
    state_out = ctx.run(ctx.on.config_changed(), state=state)
    assert NotifyingStartCharm.errors
    assert NotifyingStartCharm.seen == []
    assert state_out.get_container('foo').notices == []


def test_exiting_service_still_emits():
    """An EXITS service does start, so its notices are recorded."""
    ctx, state = _notice_state(
        behaviours={
            ServiceBehaviour(
                'myapp',
                start=ServiceStart.EXITS,
                exit_code=1,
                emits=[Notice('example.com/started')],
            )
        },
    )
    state_out = ctx.run(ctx.on.config_changed(), state=state)
    assert [notice.key for notice in state_out.get_container('foo').notices] == [
        'example.com/started'
    ]


def test_service_notice_emitted_beside_a_failing_service():
    """One service failing doesn't silence a service that did start."""
    ctx, state = _notice_state(
        behaviours={
            ServiceBehaviour('myapp', start=ServiceStart.FAILS),
            ServiceBehaviour('other', emits=[Notice('example.com/other-started')]),
        },
        services=('myapp', 'other'),
    )
    state_out = ctx.run(ctx.on.config_changed(), state=state)
    assert NotifyingStartCharm.errors
    assert [notice.key for notice in state_out.get_container('foo').notices] == [
        'example.com/other-started'
    ]


def test_service_already_running_beside_a_failing_service_emits_nothing():
    """A failed start leaves a running service alone, so it doesn't notify again."""
    ctx, state = _notice_state(
        behaviours={
            ServiceBehaviour('myapp', start=ServiceStart.FAILS),
            ServiceBehaviour('other', emits=[Notice('example.com/other-started')]),
        },
        services=('myapp', 'other'),
        running=('other',),
    )
    state_out = ctx.run(ctx.on.config_changed(), state=state)
    assert NotifyingStartCharm.errors
    assert not state_out.get_container('foo').notices


class NoticeHandlerCharm(ops.CharmBase):
    handled: list[str]

    def __init__(self, framework: ops.Framework):
        super().__init__(framework)
        framework.observe(self.on.foo_pebble_custom_notice, self._on_notice)

    def _on_notice(self, event: ops.PebbleCustomNoticeEvent):
        NoticeHandlerCharm.handled.append(event.notice.key)


def test_service_notice_can_be_handled_by_the_next_run():
    """The point of the notice reaching the output state: the next run handles it."""
    ctx, state = _notice_state(
        behaviours={ServiceBehaviour('myapp', emits=[Notice('example.com/started')])},
    )
    state_out = ctx.run(ctx.on.config_changed(), state=state)
    container_out = state_out.get_container('foo')
    (notice,) = container_out.notices

    NoticeHandlerCharm.handled = []
    handler_ctx = Context(NoticeHandlerCharm, meta={'name': 'foo', 'containers': {'foo': {}}})
    handler_ctx.run(
        handler_ctx.on.pebble_custom_notice(container=container_out, notice=notice),
        state=state_out,
    )
    assert NoticeHandlerCharm.handled == ['example.com/started']


def test_service_exits_with_shutdown_still_records_its_notices():
    """Notices the service sent before exiting are in the output state."""
    notice = Notice('example.com/up')
    container = Container(
        'foo',
        can_connect=True,
        layers={'base': _exit_layer(on_failure='shutdown')},
        service_behaviours={
            ServiceBehaviour('svc', start=ServiceStart.EXITS, emits=[notice]),
        },
    )
    ctx = Context(Charm, meta={'name': 'foo', 'containers': {'foo': {}}})
    with ctx(ctx.on.start(), State(containers={container})) as mgr:
        mgr.charm.unit.get_container('foo').start('svc')
        state_out = mgr.run()
    container_out = state_out.get_container('foo')
    assert not container_out.can_connect
    assert [n.key for n in container_out.notices] == ['example.com/up']

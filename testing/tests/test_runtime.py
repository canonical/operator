# Copyright 2023 Canonical Ltd.
# See LICENSE file for licensing details.

from __future__ import annotations

import dataclasses
import gc
import os
import pathlib
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import Mock

import pytest
from scenario import ActiveStatus, Context
from scenario._runtime import Runtime
from scenario.errors import UncaughtCharmError
from scenario.state import (
    Container,
    Event,
    Model,
    ProxyConfig,
    Relation,
    Secret,
    State,
    Storage,
    _Action,
    _CharmSpec,
)

import ops
from ops._main import _Abort


def charm_type() -> type[ops.CharmBase]:
    class _CharmEvents(ops.CharmEvents):
        pass

    class MyCharm(ops.CharmBase):
        on = _CharmEvents()
        _event = None

        def __init__(self, framework: ops.Framework):
            super().__init__(framework)
            for evt in self.on.events().values():
                self.framework.observe(evt, self._catchall)

        def _catchall(self, e: ops.EventBase):
            if self._event:
                return
            MyCharm._event = e

    return MyCharm


def test_event_emission():
    with TemporaryDirectory():
        meta: dict[str, Any] = {
            'name': 'foo',
            'requires': {'ingress-per-unit': {'interface': 'ingress_per_unit'}},
        }

        my_charm_type = charm_type()

        class MyEvt(ops.EventBase):
            pass

        my_charm_type.on.define_event('bar', MyEvt)

        charm_spec: _CharmSpec[ops.CharmBase] = _CharmSpec(
            my_charm_type,
            meta=meta,
        )
        runtime = Runtime(
            'foo',
            charm_spec,
        )

        ctx = Context(my_charm_type, meta=meta)
        with runtime.exec(
            state=State(),
            event=Event('bar'),
            context=ctx,
        ) as mgr:
            mgr.run()

        assert my_charm_type._event  # type: ignore
        assert isinstance(
            my_charm_type._event,  # type: ignore
            MyEvt,
        )


@pytest.mark.parametrize('app_name', ('foo', 'bar-baz', 'QuX2'))
@pytest.mark.parametrize('unit_id', (1, 2, 42))
def test_unit_name(app_name: str, unit_id: int):
    meta: dict[str, Any] = {
        'name': app_name,
    }

    my_charm_type = charm_type()

    charm_spec: _CharmSpec[ops.CharmBase] = _CharmSpec(
        my_charm_type,
        meta=meta,
    )
    runtime = Runtime(
        app_name,
        charm_spec,
        unit_id=unit_id,
    )

    ctx: Context[ops.CharmBase] = Context(my_charm_type, meta=meta)
    with runtime.exec(
        state=State(),
        event=Event('start'),
        context=ctx,
    ) as mgr:
        assert mgr.charm.unit.name == f'{app_name}/{unit_id}'


def test_env_clean_on_charm_error(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv('SCENARIO_BARE_CHARM_ERRORS', 'false')
    meta: dict[str, Any] = {'name': 'frank', 'requires': {'box': {'interface': 'triangle'}}}

    my_charm_type = charm_type()

    charm_spec: _CharmSpec[ops.CharmBase] = _CharmSpec(
        my_charm_type,
        meta=meta,
    )
    runtime = Runtime(
        'frank',
        charm_spec,
    )

    remote_name = 'ava'
    rel = Relation('box', remote_app_name=remote_name)
    ctx: Context[ops.CharmBase] = Context(my_charm_type, meta=meta)
    with pytest.raises(UncaughtCharmError) as exc:
        with runtime.exec(
            state=State(relations={rel}),
            event=Event('box_relation_changed', _relation=rel),
            context=ctx,
        ) as mgr:
            assert mgr._juju_context.remote_app_name == remote_name
            assert 'JUJU_REMOTE_APP' in os.environ
            _ = 1 / 0  # raise some error
    # Ensure that some other error didn't occur (like AssertionError!).
    assert 'ZeroDivisionError' in str(exc.value)

    # Ensure that the Juju environment didn't leak into the outside one.
    assert os.getenv('JUJU_REMOTE_APP', None) is None


@pytest.mark.parametrize(
    'endpoint, expected_hook_name',
    (
        # Juju keeps the endpoint name exactly as declared in the metadata and
        # only uses dashes in the event-type suffix, so an endpoint declared
        # with dashes produces an all-dashes hook name, while one declared with
        # underscores keeps those underscores in the prefix. See #2511.
        ('receive-ca-cert', 'receive-ca-cert-relation-changed'),
        ('receive_ca_cert', 'receive_ca_cert-relation-changed'),
    ),
)
def test_relation_event_juju_hook_name_preserves_endpoint_spelling(
    endpoint: str,
    expected_hook_name: str,
):
    meta: dict[str, Any] = {
        'name': 'foo',
        'requires': {endpoint: {'interface': 'certificates'}},
    }

    my_charm_type = charm_type()
    charm_spec: _CharmSpec[ops.CharmBase] = _CharmSpec(
        my_charm_type,
        meta=meta,
    )
    runtime = Runtime(
        'foo',
        charm_spec,
    )

    rel = Relation(endpoint)
    ctx: Context[ops.CharmBase] = Context(my_charm_type, meta=meta)
    with runtime.exec(
        state=State(relations={rel}),
        event=Event(f'{endpoint}_relation_changed', _relation=rel),
        context=ctx,
    ):
        assert os.environ['JUJU_HOOK_NAME'] == expected_hook_name
        assert os.environ['JUJU_DISPATCH_PATH'] == f'hooks/{expected_hook_name}'
        # Juju echoes the endpoint name verbatim in JUJU_RELATION.
        assert os.environ['JUJU_RELATION'] == endpoint


def test_juju_version_is_set_in_environ():
    version = '2.9'

    class MyCharm(ops.CharmBase):
        def __init__(self, framework: ops.Framework):
            super().__init__(framework)
            framework.observe(self.on.start, self._on_start)

        def _on_start(self, _: ops.StartEvent):
            with pytest.warns(DeprecationWarning):
                assert ops.JujuVersion.from_environ() == version

    ctx = Context(MyCharm, meta={'name': 'foo'}, juju_version=version)
    ctx.run(ctx.on.start(), State())


@pytest.mark.parametrize('exit_code', (-1, 0, 1, 42))
def test_ops_raises_abort(exit_code: int, monkeypatch: pytest.MonkeyPatch):
    class MyCharm(ops.CharmBase):
        def __init__(self, framework: ops.Framework):
            super().__init__(framework)
            framework.observe(self.on.start, self._on_start)

        def _on_start(self, _: ops.StartEvent):
            self.unit.status = ops.ActiveStatus()
            # Charms can't actually do this (_Abort is private), but this is
            # simpler than causing the framework to raise it.
            raise _Abort(exit_code)

    monkeypatch.setenv('SCENARIO_BARE_CHARM_ERRORS', 'false')
    ctx = Context(MyCharm, meta={'name': 'foo'})
    if exit_code == 0:
        state_out = ctx.run(ctx.on.start(), State())
        assert {e.handle.kind for e in ctx.emitted_events} == {'start'}
        assert state_out.unit_status == ActiveStatus()
    else:
        with pytest.raises(UncaughtCharmError) as exc:
            ctx.run(ctx.on.start(), State())
        assert isinstance(exc.value.__cause__, _Abort)
        assert exc.value.__cause__.exit_code == exit_code


def test_ops_raises_abort_zero_in_manager(monkeypatch: pytest.MonkeyPatch):
    class MyCharm(ops.CharmBase):
        def __init__(self, framework: ops.Framework):
            super().__init__(framework)
            framework.observe(self.on.start, self._on_start)

        def _on_start(self, _: ops.StartEvent):
            self.unit.status = ops.ActiveStatus()
            raise _Abort(0)

    monkeypatch.setenv('SCENARIO_BARE_CHARM_ERRORS', 'false')
    ctx = Context(MyCharm, meta={'name': 'foo'})
    # A clean early exit is normal completion for the manager, as for ctx.run().
    with ctx(ctx.on.start(), State()) as mgr:
        state_out = mgr.run()
    assert state_out.unit_status == ActiveStatus()


@dataclasses.dataclass
class PortConfig:
    port: int

    def __post_init__(self):
        if not 1 <= self.port <= 65535:
            raise ValueError('port out of range')


class LoadConfigBlockedCharm(ops.CharmBase):
    def __init__(self, framework: ops.Framework):
        super().__init__(framework)
        framework.observe(self.on.config_changed, self._on_config_changed)
        self.typed_config = self.load_config(PortConfig, errors='blocked')

    def _on_config_changed(self, _: ops.ConfigChangedEvent):
        self.unit.status = ops.ActiveStatus()


def test_load_config_blocked_in_init():
    ctx = Context(
        LoadConfigBlockedCharm,
        meta={'name': 'foo'},
        config={'options': {'port': {'type': 'int', 'default': 8080}}},
    )
    state_out = ctx.run(ctx.on.config_changed(), State(config={'port': 0}))
    # As in production, the event isn't emitted and nothing is committed.
    assert not ctx.emitted_events
    assert state_out.unit_status == ops.BlockedStatus('Invalid config: port out of range')


def test_load_config_blocked_in_init_manager():
    ctx = Context(
        LoadConfigBlockedCharm,
        meta={'name': 'foo'},
        config={'options': {'port': {'type': 'int', 'default': 8080}}},
    )
    with ctx(ctx.on.config_changed(), State(config={'port': 0})) as mgr:
        with pytest.raises(RuntimeError, match='exited early'):
            mgr.charm  # ruff: ignore[useless-expression]
        state_out = mgr.run()
    assert not ctx.emitted_events
    assert state_out.unit_status == ops.BlockedStatus('Invalid config: port out of range')


def test_load_config_blocked_in_init_finalises_once(monkeypatch: pytest.MonkeyPatch):
    shutdown = Mock()
    monkeypatch.setattr(ops.tracing, '_shutdown', shutdown)
    ctx = Context(
        LoadConfigBlockedCharm,
        meta={'name': 'foo'},
        config={'options': {'port': {'type': 'int', 'default': 8080}}},
    )
    ctx.run(ctx.on.config_changed(), State(config={'port': 0}))
    shutdown.assert_called_once()


@pytest.mark.parametrize('exit_code', (-1, 1, 42))
def test_ops_raises_nonzero_abort_in_init(exit_code: int, monkeypatch: pytest.MonkeyPatch):
    class MyCharm(ops.CharmBase):
        def __init__(self, framework: ops.Framework):
            super().__init__(framework)
            # Charms can't actually do this (_Abort is private, and the public
            # APIs that raise it in __init__ use exit code 0), but this is
            # simpler than causing the framework to raise it.
            raise _Abort(exit_code)

    monkeypatch.setenv('SCENARIO_BARE_CHARM_ERRORS', 'false')
    ctx = Context(MyCharm, meta={'name': 'foo'})
    with pytest.raises(UncaughtCharmError) as exc:
        ctx.run(ctx.on.start(), State())
    assert isinstance(exc.value.__cause__, _Abort)
    assert exc.value.__cause__.exit_code == exit_code


@pytest.mark.parametrize('exc_type', (_Abort, RuntimeError))
def test_failed_init_restores_tracing_patch(
    exc_type: type[BaseException], monkeypatch: pytest.MonkeyPatch
):
    ops_tracing = pytest.importorskip('ops_tracing')
    real_create_provider = ops_tracing._backend._create_provider
    real_exporter = ops_tracing._backend._exporter

    class MyCharm(ops.CharmBase):
        def __init__(self, framework: ops.Framework):
            super().__init__(framework)
            raise _Abort(1) if exc_type is _Abort else exc_type('boom')

    monkeypatch.setenv('SCENARIO_BARE_CHARM_ERRORS', 'false')
    # Don't rely on the garbage collector to finalise a leaked patch.
    gc_was_enabled = gc.isenabled()
    gc.disable()
    try:
        ctx = Context(MyCharm, meta={'name': 'foo'})
        with pytest.raises(UncaughtCharmError) as exc:
            ctx.run(ctx.on.start(), State())
        assert isinstance(exc.value.__cause__, exc_type)
        assert ops_tracing._backend._create_provider is real_create_provider
        assert ops_tracing._backend._exporter is real_exporter
    finally:
        if gc_was_enabled:
            gc.enable()


def test_leaked_operator_dispatch_raises(monkeypatch: pytest.MonkeyPatch):
    class MyCharm(ops.CharmBase):
        initialised = False

        def __init__(self, framework: ops.Framework):
            super().__init__(framework)
            MyCharm.initialised = True

    # A leaked OPERATOR_DISPATCH makes the dispatcher raise _Abort(0) before the
    # framework exists. That must fail the test rather than silently pass.
    monkeypatch.setenv('OPERATOR_DISPATCH', '1')
    monkeypatch.setenv('SCENARIO_BARE_CHARM_ERRORS', 'false')
    ctx = Context(MyCharm, meta={'name': 'foo'})
    with pytest.raises(UncaughtCharmError) as exc:
        ctx.run(ctx.on.start(), State())
    assert isinstance(exc.value.__cause__, _Abort)
    assert exc.value.__cause__.exit_code == 0
    assert not MyCharm.initialised


class ValueErrorCharm(ops.CharmBase):
    def __init__(self, framework: ops.Framework):
        super().__init__(framework)
        framework.observe(self.on.update_status, self._on_update_status)

    def _on_update_status(self, event: ops.EventBase):
        raise ValueError()


@pytest.mark.parametrize(
    ('expected_error', 'bare_charm_errors'),
    (
        # any non-zero string that `isdigit`
        (ValueError, '1'),
        (ValueError, '007'),
        # 'true' (case-insensitive)
        (ValueError, 'true'),
        (ValueError, 'True'),
        (ValueError, 'tRuE'),
        # falsey digits
        (UncaughtCharmError, '0'),
        (UncaughtCharmError, '00'),
        # any other value
        (UncaughtCharmError, '-1'),
        (UncaughtCharmError, 'false'),
        (UncaughtCharmError, 'yes'),
        (UncaughtCharmError, '✩ anything ✨ else ✧'),
        # the actually unset case is tested separately
        # the empty string is treated as 'any other value'
        (UncaughtCharmError, ''),
    ),
)
def test_bare_charm_errors_set(
    monkeypatch: pytest.MonkeyPatch, expected_error: type[Exception], bare_charm_errors: str
):
    monkeypatch.setenv('SCENARIO_BARE_CHARM_ERRORS', bare_charm_errors)
    ctx = Context(ValueErrorCharm, meta={'name': 'value-error'})
    with pytest.raises(expected_error):
        ctx.run(ctx.on.update_status(), State())


def test_bare_charm_errors_not_set(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv('SCENARIO_BARE_CHARM_ERRORS', raising=False)
    ctx = Context(ValueErrorCharm, meta={'name': 'value-error'})
    with pytest.raises(UncaughtCharmError):
        ctx.run(ctx.on.update_status(), State())


def _env_for(charm_meta: dict[str, Any], event: Event, state: State) -> dict[str, str]:
    """Build the dispatch env that Runtime would set, for direct assertions."""
    with TemporaryDirectory() as tmp:
        rt: Runtime[ops.CharmBase] = Runtime(
            app_name='dashchk',
            charm_spec=_CharmSpec(charm_type(), charm_meta),
            charm_root=tmp,
            unit_id=0,
        )
        return rt._get_event_env(state, event, pathlib.Path(tmp))


def test_workload_event_dispatch_path_preserves_container_name():
    """JUJU_HOOK_NAME/JUJU_DISPATCH_PATH carry the container name verbatim."""
    container = Container('temporal-worker')
    meta: dict[str, Any] = {'name': 'dashchk', 'containers': {'temporal-worker': {}}}
    event = Event('temporal-worker_pebble_ready', _container=container)
    env = _env_for(meta, event, State(containers={container}))
    assert env['JUJU_HOOK_NAME'] == 'temporal-worker-pebble-ready'
    assert env['JUJU_DISPATCH_PATH'] == 'hooks/temporal-worker-pebble-ready'
    assert env['JUJU_WORKLOAD_NAME'] == 'temporal-worker'


def test_relation_event_dispatch_path_and_id_match_juju():
    """JUJU_HOOK_NAME uses the verbatim endpoint; JUJU_RELATION_ID is ``endpoint:id``."""
    meta: dict[str, Any] = {'name': 'dashchk', 'requires': {'receive-ca-cert': {'interface': 'x'}}}
    relation = Relation('receive-ca-cert', remote_app_name='other')
    event = Event('receive-ca-cert_relation_changed', _relation=relation)
    env = _env_for(meta, event, State(relations={relation}))
    assert env['JUJU_HOOK_NAME'] == 'receive-ca-cert-relation-changed'
    assert env['JUJU_DISPATCH_PATH'] == 'hooks/receive-ca-cert-relation-changed'
    assert env['JUJU_RELATION'] == 'receive-ca-cert'
    assert env['JUJU_RELATION_ID'] == f'receive-ca-cert:{relation.id}'


def test_storage_event_dispatch_path_preserves_storage_name():
    meta: dict[str, Any] = {'name': 'dashchk', 'storage': {'my-store': {'type': 'filesystem'}}}
    storage = Storage('my-store')
    event = Event('my-store_storage_attached', _storage=storage)
    env = _env_for(meta, event, State(storages={storage}))
    assert env['JUJU_HOOK_NAME'] == 'my-store-storage-attached'
    assert env['JUJU_DISPATCH_PATH'] == 'hooks/my-store-storage-attached'


_PROXY_ENV_VARS = (
    'JUJU_CHARM_HTTP_PROXY',
    'JUJU_CHARM_HTTPS_PROXY',
    'JUJU_CHARM_NO_PROXY',
)


def test_proxy_env_vars_not_set_by_default():
    env = _env_for({'name': 'dashchk'}, Event('start'), State())
    for key in _PROXY_ENV_VARS:
        assert key not in env


def test_proxy_env_vars_juju_defaults():
    model = Model(proxy_config=ProxyConfig())
    env = _env_for({'name': 'dashchk'}, Event('start'), State(model=model))
    assert env['JUJU_CHARM_HTTP_PROXY'] == ''
    assert env['JUJU_CHARM_HTTPS_PROXY'] == ''
    assert env['JUJU_CHARM_NO_PROXY'] == '127.0.0.1,localhost,::1'


def test_proxy_env_vars_empty_string_is_set():
    model = Model(proxy_config=ProxyConfig(http='', no=()))
    env = _env_for({'name': 'dashchk'}, Event('start'), State(model=model))
    assert env['JUJU_CHARM_HTTP_PROXY'] == ''
    assert env['JUJU_CHARM_HTTPS_PROXY'] == ''
    assert env['JUJU_CHARM_NO_PROXY'] == ''


def test_no_proxy_entries_are_joined_with_commas():
    model = Model(proxy_config=ProxyConfig(no=('localhost', '10.0.0.0/8', '*.example.com', '*')))
    env = _env_for({'name': 'dashchk'}, Event('start'), State(model=model))
    assert env['JUJU_CHARM_NO_PROXY'] == 'localhost,10.0.0.0/8,*.example.com,*'


def test_action_dispatch_path_uses_actions_prefix():
    """Real Juju dispatches actions under ``actions/<name>``, not ``hooks/...-action``."""
    meta = {'name': 'dashchk'}
    action = _Action('my-action')
    event = Event('my-action_action', _action=action)
    env = _env_for(meta, event, State())
    assert env['JUJU_HOOK_NAME'] == ''
    assert env['JUJU_DISPATCH_PATH'] == 'actions/my-action'
    assert env['JUJU_ACTION_NAME'] == 'my-action'
    assert env['JUJU_ACTION_TAG'] == f'action-{action.id}'


@pytest.mark.parametrize(
    ('path', 'hook_name'),
    [
        ('update_status', 'update-status'),
        ('config_changed', 'config-changed'),
        ('upgrade_charm', 'upgrade-charm'),
        ('leader_elected', 'leader-elected'),
        ('start', 'start'),
        ('secret_changed', 'secret-changed'),
    ],
)
def test_builtin_event_dispatch_path_is_hyphenated(path: str, hook_name: str):
    """Juju hook names are hyphenated; scenario used to leak underscores."""
    meta = {'name': 'dashchk'}
    secret = Secret({'key': 'value'}, id='secret:0')
    event = Event(path, _secret=secret if path == 'secret_changed' else None)
    env = _env_for(meta, event, State(secrets={secret}))
    assert env['JUJU_HOOK_NAME'] == hook_name
    assert env['JUJU_DISPATCH_PATH'] == f'hooks/{hook_name}'

# Copyright 2023 Canonical Ltd.
# See LICENSE file for licensing details.

from __future__ import annotations

import os
import re
from typing import Any
from unittest.mock import patch

import pytest
import scenario
from scenario import Context, State
from scenario.errors import ContextSetupError, UncaughtCharmError
from scenario.state import Event, _next_action_id

import ops
from ops import CharmBase


class MyCharm(ops.CharmBase):
    pass


def test_run():
    ctx = Context(MyCharm, meta={'name': 'foo'})
    state = State()

    with patch.object(ctx, '_run') as p:
        # This would normally be set within the _run call scope.
        ctx._output_state = 'foo'  # type: ignore
        output = ctx.run(ctx.on.start(), state)
        assert output == 'foo'

    assert p.called
    e = p.call_args.kwargs['event']
    s = p.call_args.kwargs['state']

    assert isinstance(e, Event)
    assert e.name == 'start'
    assert s is state


def test_event_is_importable_by_its_private_name():
    assert scenario.state._Event is scenario.Event
    assert scenario.context._Event is scenario.Event


def test_run_action():
    ctx = Context(MyCharm, meta={'name': 'foo'})
    state = State()
    expected_id = _next_action_id(update=False)

    with patch.object(ctx, '_run') as p:
        # This would normally be set within the _run call scope.
        ctx._output_state = 'foo'  # type: ignore
        output = ctx.run(ctx.on.action('do-foo'), state)
        assert output == 'foo'

    assert p.called
    e = p.call_args.kwargs['event']
    s = p.call_args.kwargs['state']

    assert isinstance(e, Event)
    assert e.name == 'do_foo_action'
    assert e._path.juju_prefix == 'do-foo'
    assert s is state
    assert e._action is not None
    assert e._action.id == expected_id


@pytest.mark.parametrize('app_name', ('foo', 'bar', 'george'))
@pytest.mark.parametrize('unit_id', (1, 2, 42))
def test_app_name(app_name: str, unit_id: int):
    ctx = Context(MyCharm, meta={'name': 'foo'}, app_name=app_name, unit_id=unit_id)
    with ctx(ctx.on.start(), State()) as mgr:
        assert mgr.charm.app.name == app_name
        assert mgr.charm.unit.name == f'{app_name}/{unit_id}'


@pytest.mark.parametrize('machine_id', ('0', None, '42', '0/lxd/4'))
def test_machine_id_envvar(machine_id: str | None):
    ctx = Context(MyCharm, meta={'name': 'foo'}, machine_id=machine_id)
    os.environ.pop('JUJU_MACHINE_ID', None)  # cleanup env to be sure
    with ctx(ctx.on.start(), State()):
        assert os.getenv('JUJU_MACHINE_ID') == machine_id


@pytest.mark.parametrize('availability_zone', ('zone1', None, 'us-east-1a'))
def test_availability_zone_envvar(availability_zone: str | None):
    ctx = Context(MyCharm, meta={'name': 'foo'}, availability_zone=availability_zone)
    os.environ.pop('JUJU_AVAILABILITY_ZONE', None)  # cleanup env to be sure
    with ctx(ctx.on.start(), State()):
        assert os.getenv('JUJU_AVAILABILITY_ZONE') == availability_zone


@pytest.mark.parametrize('principal_unit', ('main/0', None, 'app/42'))
def test_principal_unit_envvar(principal_unit: str | None):
    ctx = Context(MyCharm, meta={'name': 'foo'}, principal_unit=principal_unit)
    os.environ.pop('JUJU_PRINCIPAL_UNIT', None)  # cleanup env to be sure
    with ctx(ctx.on.start(), State()):
        assert os.getenv('JUJU_PRINCIPAL_UNIT') == principal_unit


def test_context_manager():
    ctx = Context(MyCharm, meta={'name': 'foo'}, actions={'act': {}})
    state = State()
    with ctx(ctx.on.start(), state) as mgr:
        mgr.run()
        assert mgr.charm.meta.name == 'foo'

    with ctx(ctx.on.action('act'), state) as mgr:
        mgr.run()
        assert mgr.charm.meta.name == 'foo'


@pytest.mark.parametrize(
    'event,message',
    [
        ('start', 'like `ctx.on.start()`'),
        ('relation-changed', 'like `ctx.on.relation_changed(my_relation)`'),
        ('not_an_event', 'like `ctx.on.event()`'),
    ],
)
@pytest.mark.parametrize('use_manager', [False, True])
def test_event_passed_by_name(event: str, message: str, use_manager: bool):
    ctx = Context(MyCharm, meta={'name': 'foo'})
    with pytest.raises(TypeError, match=re.escape(message)):
        if use_manager:
            with ctx(event, State()):  # type: ignore
                pass
        else:
            ctx.run(event, State())  # type: ignore


@pytest.mark.parametrize('use_manager', [False, True])
def test_event_method_not_called(use_manager: bool):
    ctx = Context(MyCharm, meta={'name': 'foo'})
    with pytest.raises(TypeError, match=re.escape('Did you forget to add parentheses?')):
        if use_manager:
            with ctx(ctx.on.start, State()):  # type: ignore
                pass
        else:
            ctx.run(ctx.on.start, State())  # type: ignore


class _RaisingCharm(ops.CharmBase):
    def __init__(self, *args: Any):
        super().__init__(*args)
        self.framework.observe(self.on.start, self._on_start)

    def _on_start(self, _: ops.StartEvent):
        raise RuntimeError('charm went bang')


def test_context_manager_does_not_leak_env_when_implicit_run_raises(
    monkeypatch: pytest.MonkeyPatch,
):
    """Manager.__exit__ must tear down Runtime.exec() even if the implicit run() raises.

    Otherwise OPERATOR_DISPATCH (set during _Dispatcher.__init__) leaks into the
    process environment and every subsequent test in the same process hits
    `raise _Abort(0)`.
    """
    monkeypatch.delenv('OPERATOR_DISPATCH', raising=False)
    ctx = Context(_RaisingCharm, meta={'name': 'foo'})
    with pytest.raises(UncaughtCharmError):
        with ctx(ctx.on.start(), State()):
            # Deliberately don't call mgr.run() — let __exit__ trigger it,
            # then have the charm raise.
            pass
    assert 'OPERATOR_DISPATCH' not in os.environ


def test_explicit_run_does_not_leak_env_when_charm_raises(monkeypatch: pytest.MonkeyPatch):
    """Manager.run() must tear down Runtime.exec() even if ops.run() raises."""
    monkeypatch.delenv('OPERATOR_DISPATCH', raising=False)
    ctx = Context(_RaisingCharm, meta={'name': 'foo'})
    with pytest.raises(UncaughtCharmError):
        with ctx(ctx.on.start(), State()) as mgr:
            mgr.run()
    assert 'OPERATOR_DISPATCH' not in os.environ


def test_wrapped_ctx_exit_called_once_on_happy_path():
    """Runtime.exec()'s __exit__ should fire exactly once when nothing raises."""
    ctx = Context(MyCharm, meta={'name': 'foo'})
    with ctx(ctx.on.start(), State()) as mgr:
        original_exit = mgr._wrapped_ctx.__exit__
        call_count = 0

        def counting_exit(*args: Any):
            nonlocal call_count
            call_count += 1
            return original_exit(*args)

        mgr._wrapped_ctx.__exit__ = counting_exit  # type: ignore[method-assign]
        mgr.run()
        assert call_count == 1
    assert call_count == 1


def test_app_name_and_unit_id_default():
    ctx = Context(MyCharm, meta={'name': 'foo'})
    assert ctx.app_name == 'foo'
    assert ctx.unit_id == 0


def test_app_name_and_unit_id():
    ctx = Context(MyCharm, meta={'name': 'foo'}, app_name='notfoo', unit_id=42)
    assert ctx.app_name == 'notfoo'
    assert ctx.unit_id == 42


@pytest.mark.parametrize('bare_charm_errors', ('1', '0'))
def test_context_manager_uncaught_error(bare_charm_errors: str, monkeypatch: pytest.MonkeyPatch):
    class CrashyCharm(ops.CharmBase):
        def __init__(self, framework: ops.Framework):
            super().__init__(framework)
            self.framework.observe(self.on.start, self._on_start)
            os.environ['TEST_ENV_VAR'] = '1'

        def _on_start(self, event: ops.EventBase):
            raise RuntimeError('Crash!')

    monkeypatch.setenv('SCENARIO_BARE_CHARM_ERRORS', bare_charm_errors)
    ctx = Context(CrashyCharm, meta={'name': 'crashy'})
    with pytest.raises((UncaughtCharmError, RuntimeError)):
        with ctx(ctx.on.start(), State()) as mgr:
            assert os.getenv('TEST_ENV_VAR') == '1'
            mgr.run()
    assert 'TEST_ENV_VAR' not in os.environ


@pytest.mark.parametrize('bare_charm_errors', ('1', '0'))
def test_run_uncaught_error(bare_charm_errors: str, monkeypatch: pytest.MonkeyPatch):
    class CrashyCharm(ops.CharmBase):
        def __init__(self, framework: ops.Framework):
            super().__init__(framework)
            self.framework.observe(self.on.start, self._on_start)
            os.environ['TEST_ENV_VAR'] = '1'

        def _on_start(self, event: ops.EventBase):
            raise RuntimeError('Crash!')

    monkeypatch.setenv('SCENARIO_BARE_CHARM_ERRORS', bare_charm_errors)
    ctx = Context(CrashyCharm, meta={'name': 'crashy'})
    with pytest.raises((UncaughtCharmError, RuntimeError)):
        ctx.run(ctx.on.start(), State())
    assert 'TEST_ENV_VAR' not in os.environ


def test_context_manager_env_cleared():
    class GoodCharm(ops.CharmBase):
        def __init__(self, framework: ops.Framework):
            super().__init__(framework)
            self.framework.observe(self.on.start, self._on_start)
            os.environ['TEST_ENV_VAR'] = '1'

        def _on_start(self, event: ops.EventBase):
            os.environ['TEST_ENV_VAR'] = '2'

    ctx = Context(GoodCharm, meta={'name': 'crashy'})
    with ctx(ctx.on.start(), State()) as mgr:
        assert os.getenv('TEST_ENV_VAR') == '1'
        mgr.run()
    assert 'TEST_ENV_VAR' not in os.environ


def test_run_env_cleared():
    class GoodCharm(ops.CharmBase):
        def __init__(self, framework: ops.Framework):
            super().__init__(framework)
            self.framework.observe(self.on.start, self._on_start)

        def _on_start(self, event: ops.EventBase):
            os.environ['TEST_ENV_VAR'] = '1'

    ctx = Context(GoodCharm, meta={'name': 'crashy'})
    ctx.run(ctx.on.start(), State())
    assert 'TEST_ENV_VAR' not in os.environ


def test_charm_spec_is_deprecated():
    ctx = Context(CharmBase, meta={'name': 'some-name'})
    with pytest.warns(DeprecationWarning):
        _ = ctx.charm_spec  # type: ignore


CONFIG: dict[str, Any] = {
    'options': {'perambulator-abbreviation': {'type': 'string', 'default': 'pram'}}
}
ACTIONS: dict[str, Any] = {'do-foo': {'description': 'Who do? Foo do.'}}


def test_init_with_meta_only():
    meta = {'name': 'jane'}
    ctx = Context(MyCharm, meta)
    spec = ctx._charm_spec
    assert spec.meta == meta
    assert spec.config is None
    assert spec.actions is None
    ctx.run(ctx.on.update_status(), State())


def test_init_with_config_only():
    ctx = Context(MyCharm, config=CONFIG)
    spec = ctx._charm_spec
    assert spec.meta == {'name': 'MyCharm'}
    assert spec.config == CONFIG
    assert spec.actions is None
    ctx.run(ctx.on.update_status(), State())


def test_init_with_actions_only():
    ctx = Context(MyCharm, actions=ACTIONS)
    spec = ctx._charm_spec
    assert spec.meta == {'name': 'MyCharm'}
    assert spec.config is None
    assert spec.actions == ACTIONS
    ctx.run(ctx.on.update_status(), State())


def test_init_with_no_meta():
    with pytest.raises(ContextSetupError):
        Context(MyCharm)


def test_init_and_run_with_bad_meta():
    bad_meta = {'a truth universally acknowledged': 'it'}
    ctx = Context(MyCharm, bad_meta)
    spec = ctx._charm_spec
    assert spec.meta == bad_meta
    assert spec.config is None
    assert spec.actions is None
    with pytest.raises((UncaughtCharmError, KeyError), match='name'):
        ctx.run(ctx.on.update_status(), State())


def test_init_with_charmcraft_yaml_as_meta_w_actions():
    charmcraft_yaml = {'name': 'mary', 'actions': ACTIONS}
    ctx = Context(MyCharm, charmcraft_yaml)
    spec = ctx._charm_spec
    assert spec.meta == {'name': 'mary'}
    assert spec.config is None
    assert spec.actions == charmcraft_yaml['actions']
    ctx.run(ctx.on.update_status(), State())


def test_init_with_charmcraft_yaml_as_meta_w_config():
    charmcraft_yaml = {'name': 'lydia', 'config': CONFIG}
    ctx = Context(MyCharm, charmcraft_yaml)
    spec = ctx._charm_spec
    assert spec.meta == {'name': 'lydia'}
    assert spec.config == charmcraft_yaml['config']
    assert spec.actions is None
    ctx.run(ctx.on.update_status(), State())


def test_init_with_charmcraft_yaml_as_meta_w_config_and_actions_only():
    ctx = Context(MyCharm, {'config': CONFIG, 'actions': ACTIONS})
    spec = ctx._charm_spec
    assert spec.meta == {}
    assert spec.config == CONFIG
    assert spec.actions == ACTIONS
    with pytest.raises((UncaughtCharmError, KeyError), match='name'):
        ctx.run(ctx.on.update_status(), State())


def test_init_with_full_charmcraft_yaml_as_meta():
    charmcraft_yaml = {'name': 'anne', 'config': CONFIG, 'actions': ACTIONS}
    ctx = Context(MyCharm, charmcraft_yaml)
    spec = ctx._charm_spec
    assert spec.meta == {'name': 'anne'}
    assert spec.config == charmcraft_yaml['config']
    assert spec.actions == charmcraft_yaml['actions']
    ctx.run(ctx.on.update_status(), State())


def test_init_with_charmcraft_yaml_extensions_as_meta():
    charmcraft_yaml = {'name': 'flask', 'extensions': ['flask-framework']}
    spec = Context(MyCharm, charmcraft_yaml)._charm_spec
    # Expanded the same way as when the file is loaded from the charm root.
    assert 'extensions' not in spec.meta
    assert 'flask-app' in spec.meta['containers']
    assert spec.config is not None and 'webserver-threads' in spec.config['options']
    assert spec.actions is not None and 'rotate-secret-key' in spec.actions


def test_init_with_charmcraft_yaml_extensions_and_local_config():
    config = {'options': {'match': {'type': 'string', 'default': 'darcy'}}}
    charmcraft_yaml = {'name': 'flask', 'extensions': ['flask-framework'], 'config': config}
    spec = Context(MyCharm, charmcraft_yaml)._charm_spec
    assert spec.config is not None
    assert 'match' in spec.config['options']
    assert 'webserver-threads' in spec.config['options']


def test_init_with_charmcraft_yaml_extensions_and_explicit_config():
    charmcraft_yaml = {'name': 'flask', 'extensions': ['flask-framework']}
    config = {'options': {'match': {'type': 'string', 'default': 'darcy'}}}
    with pytest.raises(ValueError, match="'flask-framework' extension provides config"):
        Context(MyCharm, charmcraft_yaml, config=config)


def test_init_with_charmcraft_yaml_extensions_and_explicit_actions():
    charmcraft_yaml = {'name': 'flask', 'extensions': ['flask-framework']}
    actions = {'do-bar': {'description': 'Do `bar`, whatever that is.'}}
    with pytest.raises(ValueError, match="'flask-framework' extension provides actions"):
        Context(MyCharm, charmcraft_yaml, actions=actions)


@pytest.mark.parametrize(
    'field,value',
    [
        ('assumes', ['k8s-api']),
        ('containers', {'flask-app': {'resource': 'flask-app-image'}}),
        ('peers', {'secret-storage': {'interface': 'secret-storage'}}),
        (
            'resources',
            {'flask-app-image': {'type': 'oci-image', 'description': 'flask application image.'}},
        ),
    ],
)
def test_init_with_charmcraft_yaml_extensions_and_identical_protected_field(
    field: str, value: Any
):
    # charmcraft accepts these when they're the same as the extension's.
    charmcraft_yaml = {'name': 'flask', 'extensions': ['flask-framework'], field: value}
    spec = Context(MyCharm, charmcraft_yaml)._charm_spec
    assert spec.meta[field] == value


@pytest.mark.parametrize(
    'field,value',
    [
        ('assumes', ['k8s-api', 'juju >= 3.4']),
        (
            'containers',
            {
                'flask-app': {'resource': 'flask-app-image'},
                'other': {'resource': 'other-image'},
            },
        ),
        ('containers', {'other': {'resource': 'other-image'}}),
    ],
)
def test_init_with_charmcraft_yaml_extensions_and_different_protected_field(
    field: str, value: Any
):
    # charmcraft rejects any other value, even one that adds to the extension's.
    charmcraft_yaml = {'name': 'flask', 'extensions': ['flask-framework'], field: value}
    with pytest.raises(ValueError, match=rf"'{field}' in charmcraft\.yaml conflicts"):
        Context(MyCharm, charmcraft_yaml)


def test_init_with_charmcraft_yaml_extensions_as_a_string():
    charmcraft_yaml = {'name': 'flask', 'extensions': 'flask-framework'}
    with pytest.raises(ValueError, match='list of extension names, not a string'):
        Context(MyCharm, charmcraft_yaml)


@pytest.mark.parametrize(
    'empty', [{'config': None}, {'actions': None}, {'config': {'options': None}}]
)
def test_init_with_charmcraft_yaml_extensions_and_empty_section(empty: dict[str, Any]):
    charmcraft_yaml = {'name': 'flask', 'extensions': ['flask-framework'], **empty}
    spec = Context(MyCharm, charmcraft_yaml)._charm_spec
    assert spec.config is not None and 'webserver-threads' in spec.config['options']
    assert spec.actions is not None and 'rotate-secret-key' in spec.actions


# Giving a section both in meta and separately is reported as that, rather
# than as a conflict with the extension.
def test_init_with_charmcraft_yaml_extensions_and_config_in_both_places():
    charmcraft_yaml = {'name': 'flask', 'extensions': ['flask-framework'], 'config': CONFIG}
    with pytest.raises(ValueError, match='Cannot specify config in both'):
        Context(MyCharm, charmcraft_yaml, config=CONFIG)


def test_init_with_charmcraft_yaml_extensions_and_actions_in_both_places():
    charmcraft_yaml = {'name': 'flask', 'extensions': ['flask-framework'], 'actions': ACTIONS}
    with pytest.raises(ValueError, match='Cannot specify actions in both'):
        Context(MyCharm, charmcraft_yaml, actions=ACTIONS)


def test_init_with_unknown_extension_and_explicit_config():
    charmcraft_yaml = {'name': 'foo', 'extensions': ['not-an-extension']}
    config = {'options': {'match': {'type': 'string', 'default': 'darcy'}}}
    with pytest.warns(UserWarning, match='Unknown charmcraft extension') as record:
        spec = Context(MyCharm, charmcraft_yaml, config=config)._charm_spec
    assert spec.config == config
    # The warning points at the code that created the Context.
    assert record[0].filename == __file__


def test_init_with_full_charmcraft_yaml_as_meta_and_explicit_config():
    charmcraft_yaml = {'name': 'elizabeth', 'config': CONFIG, 'actions': ACTIONS}
    config = {'options': {'match': {'type': 'string', 'default': 'darcy'}}}
    with pytest.raises(ValueError, match='config'):
        Context(MyCharm, charmcraft_yaml, config=config)


def test_init_with_full_charmcraft_yaml_as_meta_and_explicit_actions():
    charmcraft_yaml = {'name': 'catherine', 'config': CONFIG, 'actions': ACTIONS}
    actions = {'do-bar': {'description': 'Do `bar`, whatever that is.'}}
    with pytest.raises(ValueError, match='actions'):
        Context(MyCharm, charmcraft_yaml, actions=actions)


def test_framework_closed_exactly_once_per_run():
    # Charm libraries (for example tempo's charm_tracing) replace the
    # framework's close with a wrapper that is not safe to invoke twice, so
    # a run must close the framework exactly once.
    close_calls: list[int] = []

    class WrappingCharm(ops.CharmBase):
        def __init__(self, framework: ops.Framework):
            super().__init__(framework)
            original_close = framework.close

            def wrap_close():
                close_calls.append(1)
                if len(close_calls) > 1:
                    raise RuntimeError('framework.close() called twice')
                original_close()

            framework.close = wrap_close

    ctx = Context(WrappingCharm, meta={'name': 'foo'})
    ctx.run(ctx.on.start(), State())
    assert len(close_calls) == 1


def test_framework_closed_when_manager_scope_raises():
    # If the test body raises before the event is emitted, the framework
    # (and so the SQLite storage) must still be released on the way out.
    captured: dict[str, ops.Framework] = {}

    class CapturingCharm(ops.CharmBase):
        def __init__(self, framework: ops.Framework):
            super().__init__(framework)
            captured['framework'] = framework

    ctx = Context(CapturingCharm, meta={'name': 'foo'})
    with pytest.raises(RuntimeError, match='boom'):
        with ctx(ctx.on.start(), State()):
            raise RuntimeError('boom')
    assert captured['framework']._closed

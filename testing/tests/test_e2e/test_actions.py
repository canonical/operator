# Copyright 2023 Canonical Ltd.
# See LICENSE file for licensing details.

from __future__ import annotations

from typing import Any

import pytest
from scenario import Context
from scenario.errors import StateValidationError
from scenario.state import Relation, State, _Action, _next_action_id

from ops._private.harness import ActionFailed
from ops.charm import ActionEvent, CharmBase
from ops.framework import Framework
from ops.model import ModelError


@pytest.fixture(scope='function')
def mycharm() -> type[CharmBase]:
    class MyCharm(CharmBase):
        _evt_handler = None

        def __init__(self, framework: Framework):
            super().__init__(framework)
            for evt in self.on.events().values():
                self.framework.observe(evt, self._on_event)

        def _on_event(self, event: ActionEvent):
            if handler := self._evt_handler:
                handler(event)

    return MyCharm


@pytest.mark.parametrize('baz_value', (True, False))
def test_action_event(mycharm: type[CharmBase], baz_value: bool):
    ctx: Context[CharmBase] = Context(
        mycharm,
        meta={'name': 'foo'},
        actions={'foo': {'params': {'bar': {'type': 'number'}, 'baz': {'type': 'boolean'}}}},
    )
    state = ctx.run(ctx.on.action('foo', params={'baz': baz_value, 'bar': 10}), State())

    assert isinstance(state, State)
    evt = ctx.emitted_events[0]
    assert isinstance(evt, ActionEvent)
    assert evt.params['bar'] == 10
    assert evt.params['baz'] is baz_value


def test_action_params_defaults(mycharm: type[CharmBase]):
    ctx: Context[CharmBase] = Context(
        mycharm,
        meta={'name': 'foo'},
        actions={
            'foo': {
                'params': {
                    'compress': {'type': 'boolean', 'default': True},
                    'level': {'type': 'integer', 'default': 5},
                    'name': {'type': 'string'},
                    'tag': {'type': 'string'},
                },
            },
        },
    )
    ctx.run(ctx.on.action('foo', params={'name': 'x', 'level': 9}), State())

    evt = ctx.emitted_events[0]
    assert isinstance(evt, ActionEvent)
    assert evt.params == {'compress': True, 'level': 9, 'name': 'x'}


@pytest.mark.parametrize(
    'params,expected',
    [
        ({}, {'compression': {'kind': 'gzip', 'quality': 5}}),
        ({'compression': {'kind': 'xz'}}, {'compression': {'kind': 'xz', 'quality': 5}}),
    ],
)
def test_action_params_nested_defaults(
    mycharm: type[CharmBase], params: dict[str, Any], expected: dict[str, Any]
):
    ctx: Context[CharmBase] = Context(
        mycharm,
        meta={'name': 'foo'},
        actions={
            'foo': {
                'params': {
                    'compression': {
                        'type': 'object',
                        'properties': {
                            'kind': {'type': 'string', 'default': 'gzip'},
                            'quality': {'type': 'integer', 'default': 5},
                        },
                    },
                    'options': {
                        'type': 'object',
                        'properties': {'verbose': {'type': 'boolean'}},
                    },
                },
            },
        },
    )
    ctx.run(ctx.on.action('foo', params=params), State())

    evt = ctx.emitted_events[0]
    assert isinstance(evt, ActionEvent)
    assert evt.params == expected


def test_action_params_default_is_copied():
    class MyCharm(CharmBase):
        def __init__(self, framework: Framework):
            super().__init__(framework)
            framework.observe(self.on.foo_action, self._on_foo_action)

        def _on_foo_action(self, event: ActionEvent):
            event.set_results({'tags': ','.join(event.params['tags'])})
            event.params['tags'].append('extra')

    ctx = Context(
        MyCharm,
        meta={'name': 'foo'},
        actions={
            'foo': {
                'params': {
                    'tags': {
                        'type': 'array',
                        'default': ['a'],
                    },
                },
            },
        },
    )
    ctx.run(ctx.on.action('foo'), State())
    ctx.run(ctx.on.action('foo'), State())
    assert ctx.action_results == {'tags': 'a'}


def test_action_no_results():
    class MyCharm(CharmBase):
        def __init__(self, framework: Framework):
            super().__init__(framework)
            framework.observe(self.on.act_action, self._on_act_action)

        def _on_act_action(self, _: ActionEvent):
            pass

    ctx = Context(MyCharm, meta={'name': 'foo'}, actions={'act': {}})
    ctx.run(ctx.on.action('act'), State())
    assert ctx.action_results is None
    assert ctx.action_logs == []


@pytest.mark.parametrize('res_value', ('one', 1, [2], ['bar'], (1,), {1, 2}))
def test_action_event_results_invalid(mycharm: type[CharmBase], res_value: object):
    def handle_evt(charm: CharmBase, evt: ActionEvent):
        with pytest.raises((TypeError, AttributeError)):
            evt.set_results(res_value)  # type: ignore

    mycharm._evt_handler = handle_evt  # type: ignore

    ctx = Context(mycharm, meta={'name': 'foo'}, actions={'foo': {}})
    ctx.run(ctx.on.action('foo'), State())


@pytest.mark.parametrize('res_value', ({'a': {'b': {'c'}}}, {'d': 'e'}))
def test_action_event_results_valid(mycharm: type[CharmBase], res_value: dict[str, Any]):
    def handle_evt(_: CharmBase, evt: ActionEvent):
        if not isinstance(evt, ActionEvent):
            return
        evt.set_results(res_value)
        evt.log('foo')
        evt.log('bar')

    mycharm._evt_handler = handle_evt  # type: ignore

    ctx = Context(mycharm, meta={'name': 'foo'}, actions={'foo': {}})

    ctx.run(ctx.on.action('foo'), State())

    assert ctx.action_results == res_value


@pytest.mark.parametrize(
    'res_value,reserved',
    [
        ({'stdout': 'x'}, 'stdout'),
        ({'stderr-encoding': 'x'}, 'stderr-encoding'),
        ({'a': {'stdout': 'x'}}, 'stdout'),
        ({'stderr.a': 'x'}, 'stderr'),
    ],
)
def test_action_event_results_reserved_key(
    mycharm: type[CharmBase], res_value: dict[str, Any], reserved: str
):
    def handle_evt(charm: CharmBase, evt: ActionEvent):
        if not isinstance(evt, ActionEvent):
            return
        # Juju rejects these names as any part of a key.
        with pytest.raises(ModelError, match=f'cannot set reserved action key "{reserved}"'):
            evt.set_results(res_value)

    mycharm._evt_handler = handle_evt  # type: ignore

    ctx = Context(mycharm, meta={'name': 'foo'}, actions={'foo': {}})
    ctx.run(ctx.on.action('foo'), State())
    assert ctx.action_results is None


@pytest.mark.parametrize(
    'res_value', [{'stdoutx': 'x'}, {'my-stdout': 'x'}, {'a': {'b-stderr': 'c'}}]
)
def test_action_event_results_not_reserved(mycharm: type[CharmBase], res_value: dict[str, Any]):
    def handle_evt(charm: CharmBase, evt: ActionEvent):
        if not isinstance(evt, ActionEvent):
            return
        evt.set_results(res_value)

    mycharm._evt_handler = handle_evt  # type: ignore

    ctx = Context(mycharm, meta={'name': 'foo'}, actions={'foo': {}})
    ctx.run(ctx.on.action('foo'), State())
    assert ctx.action_results == res_value


@pytest.mark.parametrize('res_value', ({'a': {'b': {'c'}}}, {'d': 'e'}))
def test_action_event_outputs(mycharm: type[CharmBase], res_value: dict[str, Any]):
    def handle_evt(_: CharmBase, evt: ActionEvent):
        if not isinstance(evt, ActionEvent):
            return

        evt.set_results({'my-res': res_value})
        evt.log('log1')
        evt.log('log2')
        evt.fail('failed becozz')

    mycharm._evt_handler = handle_evt  # type: ignore

    ctx = Context(mycharm, meta={'name': 'foo'}, actions={'foo': {}})
    with pytest.raises(ActionFailed) as exc_info:
        ctx.run(ctx.on.action('foo'), State())
    assert exc_info.value.message == 'failed becozz'
    assert ctx.action_results == {'my-res': res_value}
    assert ctx.action_logs == ['log1', 'log2']


def test_action_event_fail(mycharm: type[CharmBase]):
    def handle_evt(_: CharmBase, evt: ActionEvent):
        if not isinstance(evt, ActionEvent):
            return
        evt.fail('action failed!')

    mycharm._evt_handler = handle_evt  # type: ignore

    ctx = Context(mycharm, meta={'name': 'foo'}, actions={'foo': {}})
    with pytest.raises(ActionFailed) as exc_info:
        ctx.run(ctx.on.action('foo'), State())
    assert exc_info.value.message == 'action failed!'


def test_action_event_fail_context_manager(mycharm: type[CharmBase]):
    def handle_evt(_: CharmBase, evt: ActionEvent):
        if not isinstance(evt, ActionEvent):
            return
        evt.fail('action failed!')

    mycharm._evt_handler = handle_evt  # type: ignore

    ctx = Context(mycharm, meta={'name': 'foo'}, actions={'foo': {}})
    with pytest.raises(ActionFailed) as exc_info:
        with ctx(ctx.on.action('foo'), State()):
            assert False, 'ActionFailed should be raised in the context manager.'
    assert exc_info.value.message == 'action failed!'


def test_action_continues_after_fail():
    class MyCharm(CharmBase):
        def __init__(self, framework: Framework):
            super().__init__(framework)
            framework.observe(self.on.foo_action, self._on_foo_action)

        def _on_foo_action(self, event: ActionEvent):
            event.log('starting')
            event.set_results({'initial': 'result'})
            event.fail('oh no!')
            event.set_results({'final': 'result'})

    ctx = Context(MyCharm, meta={'name': 'foo'}, actions={'foo': {}})
    with pytest.raises(ActionFailed) as exc_info:
        ctx.run(ctx.on.action('foo'), State())
    assert exc_info.value.message == 'oh no!'
    assert ctx.action_logs == ['starting']
    assert ctx.action_results == {'initial': 'result', 'final': 'result'}


def test_action_set_stores_a_copy(mycharm: type[CharmBase]):
    seen: list[dict[str, Any]] = []

    def handle_evt(charm: CharmBase, evt: ActionEvent):
        if not isinstance(evt, ActionEvent):
            return
        results = {'a': '1'}
        evt.set_results(results)
        evt.set_results({'b': '2'})
        # The second call must not have mutated the charm's own dict.
        seen.append(dict(results))
        # A later change to the charm's dict must not leak into the results.
        results['c'] = '3'

    mycharm._evt_handler = handle_evt  # type: ignore

    ctx = Context(mycharm, meta={'name': 'foo'}, actions={'foo': {}})
    ctx.run(ctx.on.action('foo'), State())

    assert seen[0] == {'a': '1'}
    assert ctx.action_results == {'a': '1', 'b': '2'}


def test_action_set_copies_nested_values(mycharm: type[CharmBase]):
    def handle_evt(charm: CharmBase, evt: ActionEvent):
        if not isinstance(evt, ActionEvent):
            return
        first = {'a': {'x': '1'}}
        evt.set_results(first)
        second = {'b': {'y': '2'}}
        evt.set_results(second)
        first['a']['x'] = 'changed'
        second['b']['y'] = 'changed'

    mycharm._evt_handler = handle_evt  # type: ignore

    ctx = Context(mycharm, meta={'name': 'foo'}, actions={'foo': {}})
    ctx.run(ctx.on.action('foo'), State())
    assert ctx.action_results == {'a': {'x': '1'}, 'b': {'y': '2'}}


def test_action_set_relation_data_value(mycharm: type[CharmBase]):
    def handle_evt(charm: CharmBase, evt: ActionEvent):
        if not isinstance(evt, ActionEvent):
            return
        relation = charm.model.get_relation('db')
        assert relation is not None
        evt.set_results({'local': relation.data[charm.app]})
        relation.data[charm.app]['k'] = 'changed'

    mycharm._evt_handler = handle_evt  # type: ignore

    ctx = Context(
        mycharm,
        meta={'name': 'foo', 'requires': {'db': {'interface': 'db'}}},
        actions={'foo': {}},
    )
    relation = Relation('db', local_app_data={'k': 'v'})
    ctx.run(ctx.on.action('foo'), State(relations={relation}, leader=True))
    assert ctx.action_results == {'local': {'k': 'v'}}


def test_action_set_results_shared_dict_survives_context_reuse():
    """Reusing a Context must not empty a results dict the charm still holds."""
    # A dict the charm passes to set_results on every run, as a charm that
    # keeps a module-level results dict would do.
    shared_results = {'a': '1'}

    class MyCharm(CharmBase):
        def __init__(self, framework: Framework):
            super().__init__(framework)
            framework.observe(self.on.foo_action, self._on_foo_action)

        def _on_foo_action(self, event: ActionEvent):
            event.set_results(shared_results)

    ctx = Context(MyCharm, meta={'name': 'foo'}, actions={'foo': {}})
    ctx.run(ctx.on.action('foo'), State())
    assert shared_results == {'a': '1'}
    assert ctx.action_results == {'a': '1'}

    # Not recommended, but run another action in the same context.
    ctx.run(ctx.on.action('foo'), State())
    # Clearing the recorded results at the start of the second run must not
    # empty the charm's dict, which is still the same object.
    assert shared_results == {'a': '1'}
    assert ctx.action_results == {'a': '1'}


def test_action_event_has_id(mycharm: type[CharmBase]):
    def handle_evt(_: CharmBase, evt: ActionEvent):
        if not isinstance(evt, ActionEvent):
            return
        assert isinstance(evt.id, str) and evt.id != ''

    mycharm._evt_handler = handle_evt  # type: ignore

    ctx = Context(mycharm, meta={'name': 'foo'}, actions={'foo': {}})
    ctx.run(ctx.on.action('foo'), State())


def test_action_event_has_override_id(mycharm: type[CharmBase]):
    uuid = '0ddba11-cafe-ba1d-5a1e-dec0debad'

    def handle_evt(charm: CharmBase, evt: ActionEvent):
        if not isinstance(evt, ActionEvent):
            return
        assert evt.id == uuid

    mycharm._evt_handler = handle_evt  # type: ignore

    ctx = Context(mycharm, meta={'name': 'foo'}, actions={'foo': {}})
    ctx.run(ctx.on.action('foo', id=uuid), State())


def test_two_actions_same_context():
    class MyCharm(CharmBase):
        def __init__(self, framework: Framework):
            super().__init__(framework)
            framework.observe(self.on.foo_action, self._on_foo_action)
            framework.observe(self.on.bar_action, self._on_bar_action)

        def _on_foo_action(self, event: ActionEvent):
            event.log('foo')
            event.set_results({'foo': 'result'})

        def _on_bar_action(self, event: ActionEvent):
            event.log('bar')
            event.set_results({'bar': 'result'})

    ctx = Context(MyCharm, meta={'name': 'foo'}, actions={'foo': {}, 'bar': {}})
    ctx.run(ctx.on.action('foo'), State())
    assert ctx.action_results == {'foo': 'result'}
    assert ctx.action_logs == ['foo']
    # Not recommended, but run another action in the same context.
    ctx.run(ctx.on.action('bar'), State())
    assert ctx.action_results == {'bar': 'result'}
    assert ctx.action_logs == ['bar']


def test_positional_arguments():
    with pytest.raises(TypeError):
        _Action('foo', {})  # type: ignore


@pytest.mark.parametrize('name', ('do-backup', 'a', '0', 'do-backup-2', '00-7'))
def test_action_name_valid(name: str):
    assert _Action(name).name == name


@pytest.mark.parametrize('name', ('do_backup', 'Backup', '-backup', 'backup-', '', 'bäckup'))
def test_action_name_invalid(name: str):
    # Juju rejects actions.yaml entries whose names are not lowercase
    # alphanumeric-and-hyphen, starting and ending alphanumeric (notably,
    # underscores are not allowed).
    with pytest.raises(StateValidationError):
        _Action(name)


def test_default_arguments():
    expected_id = _next_action_id(update=False)
    name = 'foo'
    action = _Action(name)
    assert action.name == name
    assert action.params == {}
    assert action.id == expected_id


def test_action_get_returns_copy(mycharm: type[CharmBase]):
    """Mutating the dict returned by action_get() must not affect subsequent calls.

    ActionEvent.params is populated via the backend's action_get() method.
    Each call to action_get() should return an independent copy so that
    mutations do not leak into the Scenario state.
    """
    results: list[tuple[dict[str, Any], dict[str, Any]]] = []

    def handle_evt(_: CharmBase, evt: ActionEvent) -> None:
        if not isinstance(evt, ActionEvent):
            return
        backend = evt.framework.model._backend
        first = backend.action_get()
        first['bar'] = 'MUTATED'
        first['extra'] = 'INJECTED'
        second = backend.action_get()
        results.append((first, second))

    mycharm._evt_handler = handle_evt  # type: ignore

    ctx: Context[CharmBase] = Context(
        mycharm,
        meta={'name': 'foo'},
        actions={'foo': {'params': {'bar': {'type': 'number'}}}},
    )
    ctx.run(ctx.on.action('foo', params={'bar': 10}), State())

    assert len(results) == 1
    mutated, fresh = results[0]
    # The mutated copy should have our changes.
    assert mutated['bar'] == 'MUTATED'
    assert mutated['extra'] == 'INJECTED'
    # The fresh copy must reflect the original params, unaffected.
    assert fresh == {'bar': 10}
    assert 'extra' not in fresh

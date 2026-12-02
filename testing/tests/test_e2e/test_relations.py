# Copyright 2023 Canonical Ltd.
# See LICENSE file for licensing details.

from __future__ import annotations

from collections.abc import Callable
from typing import Any, ClassVar

import pytest
from scenario import Context, PeerRelation, Relation, State, SubordinateRelation
from scenario.errors import StateValidationError, UncaughtCharmError
from scenario.state import (
    RelationBase,
    _next_relation_id,
)

import ops
from tests.helpers import trigger


class CharmEvents(ops.CharmEvents):
    @classmethod
    def define_event(cls, event_kind: str, event_type: type[ops.EventBase]):
        if getattr(cls, event_kind, None):
            delattr(cls, event_kind)
        return super().define_event(event_kind, event_type)


class Charm(ops.CharmBase):
    _call: ClassVar[Callable[[Any], None] | None] = None
    called: ClassVar[bool] = False
    on: ClassVar[CharmEvents] = CharmEvents()

    def __init__(self, framework: ops.Framework):
        super().__init__(framework)
        for evt in self.on.events().values():
            framework.observe(evt, self._on_event)

    def _on_event(self, event: ops.EventBase) -> None:
        if Charm._call:
            Charm.called = True
            Charm._call(event)


@pytest.fixture(autouse=True)
def reset_charm_state():
    """Reset class-level state before each test."""
    Charm._call = None
    Charm.called = False
    yield
    Charm._call = None
    Charm.called = False


def test_get_relation():
    def pre_event(charm: ops.CharmBase):
        assert charm.model.get_relation('foo')
        assert charm.model.get_relation('bar') is None
        assert charm.model.get_relation('qux')
        assert charm.model.get_relation('zoo') is None

    trigger(
        State(
            config={'foo': 'bar'},
            leader=True,
            relations={
                Relation(endpoint='foo', interface='foo', remote_app_name='remote'),
                Relation(endpoint='qux', interface='qux', remote_app_name='remote'),
            },
        ),
        'start',
        Charm,
        meta={
            'name': 'local',
            'requires': {
                'foo': {'interface': 'foo'},
                'bar': {'interface': 'bar'},
            },
            'provides': {
                'qux': {'interface': 'qux'},
                'zoo': {'interface': 'zoo'},
            },
        },
        config={'options': {'foo': {'type': 'string'}}},
        pre_event=pre_event,
    )


@pytest.mark.parametrize('test_context', ['init', 'event'])
@pytest.mark.parametrize(
    'is_leader', [pytest.param(True, id='leader'), pytest.param(False, id='minion')]
)
def test_relation_validates_access(is_leader: bool, test_context: str):
    """Test that relation databag read/write access in __init__ is the same as in observers."""

    class ValidateCharm(ops.CharmBase):
        def __init__(self, framework: ops.Framework):
            super().__init__(framework)
            framework.observe(self.on['my-act'].action, self._on_action)
            self.test_validation('init')

        def _on_action(self, action: ops.ActionEvent):
            self.test_validation('event')

        def test_validation(self, context: str):
            if context != test_context:
                return
            nonlocal validated
            validated += 1
            rel = self.model.get_relation('my-rel')
            assert rel is not None

            # remote application databag
            # any unit can read the remote application databag
            remote_app_data = rel.data[rel.app]
            assert remote_app_data['k'] == 'remote val'
            assert len(remote_app_data.items()) == 1
            # no unit can write to the remote application databag
            with pytest.raises(ops.RelationDataAccessError):
                remote_app_data['k'] = 'something'

            # local application databag
            local_app_data = rel.data[self.app]
            # only the leader can read or write the local application databag
            if self.unit.is_leader():
                assert local_app_data['k'] == 'local val'  # test read
                local_app_data['k'] = 'new val'  # test write
                assert len(local_app_data.items()) == 1
                assert 'k' in local_app_data
            else:
                with pytest.raises(ops.RelationDataAccessError):
                    local_app_data['k']
                # Reads that don't go via __getitem__ are validated as well, so that
                # they raise here rather than a ModelError at real runtime.
                with pytest.raises(ops.RelationDataAccessError):
                    len(local_app_data.items())
                with pytest.raises(ops.RelationDataAccessError):
                    _ = 'k' in local_app_data

    ctx = Context(
        ValidateCharm,
        meta={
            'name': 'charm',
            'requires': {'my-rel': {'interface': 'my-face'}},
        },
        actions={'my-act': {}},
    )
    rel_in = Relation(
        endpoint='my-rel',
        local_app_data={'k': 'local val'},
        remote_app_data={'k': 'remote val'},
    )
    validated = 0
    ctx.run(ctx.on.action('my-act'), State(relations={rel_in}, leader=is_leader))
    assert validated


@pytest.mark.parametrize('is_leader', [True, False])
def test_relation_broken_validates_access(is_leader: bool):
    """Test that relation-broken has the same databag read access as other relation events."""
    validated = False

    class ValidateCharm(ops.CharmBase):
        def __init__(self, framework: ops.Framework):
            super().__init__(framework)
            framework.observe(self.on['my-rel'].relation_broken, self._on_broken)

        def _on_broken(self, event: ops.RelationBrokenEvent):
            nonlocal validated
            assert event.relation.data[event.relation.app]['k'] == 'remote val'
            local_app_data = event.relation.data[self.app]
            if self.unit.is_leader():
                assert local_app_data['k'] == 'local val'
            else:
                with pytest.raises(ops.RelationDataAccessError):
                    local_app_data['k']
                with pytest.raises(ops.RelationDataAccessError):
                    _ = 'k' in local_app_data
                with pytest.raises(ops.RelationDataAccessError):
                    len(local_app_data)
                with pytest.raises(ops.RelationDataAccessError):
                    list(local_app_data)
            validated = True

    ctx = Context(
        ValidateCharm,
        meta={
            'name': 'charm',
            'requires': {'my-rel': {'interface': 'my-face'}},
        },
    )
    rel_in = Relation(
        endpoint='my-rel',
        local_app_data={'k': 'local val'},
        remote_app_data={'k': 'remote val'},
    )
    ctx.run(ctx.on.relation_broken(rel_in), State(relations={rel_in}, leader=is_leader))
    assert validated


def test_peer_relation_broken_allows_app_data_read():
    """Test that a non-leader can read its peer app databag in relation-broken."""
    peer_data: dict[str, str] | None = None

    class PeerCharm(ops.CharmBase):
        def __init__(self, framework: ops.Framework):
            super().__init__(framework)
            framework.observe(self.on['my-peer'].relation_broken, self._on_broken)

        def _on_broken(self, event: ops.RelationBrokenEvent):
            nonlocal peer_data
            peer_data = dict(event.relation.data[self.app])

    ctx = Context(
        PeerCharm, meta={'name': 'charm', 'peers': {'my-peer': {'interface': 'my-face'}}}
    )
    rel_in = PeerRelation(endpoint='my-peer', local_app_data={'k': 'peer val'})
    ctx.run(ctx.on.relation_broken(rel_in), State(relations={rel_in}, leader=False))
    assert peer_data == {'k': 'peer val'}


def test_gone_relation_app_data_reads_as_empty():
    """Test that a non-leader's own app databag on a removed relation is empty."""
    app_data: dict[str, str] | None = None

    class GoneCharm(ops.CharmBase):
        def __init__(self, framework: ops.Framework):
            super().__init__(framework)
            framework.observe(self.on.update_status, self._on_update_status)

        def _on_update_status(self, event: ops.UpdateStatusEvent):
            nonlocal app_data
            relation = self.model.get_relation('my-rel', 42)
            assert relation is not None
            assert not relation.active
            app_data = dict(relation.data[self.app])

    ctx = Context(
        GoneCharm, meta={'name': 'charm', 'requires': {'my-rel': {'interface': 'my-face'}}}
    )
    ctx.run(ctx.on.update_status(), State(leader=False))
    assert app_data == {}


def test_relation_set_single_add_del_change():
    relation_name = 'relation-name'

    class SetCharm(ops.CharmBase):
        def __init__(self, framework: ops.Framework):
            super().__init__(framework)
            framework.observe(self.on.update_status, self._update_status)

        def _update_status(self, event: ops.EventBase):
            rel = self.model.get_relation(relation_name)
            assert rel is not None
            data = rel.data[self.unit]
            data['to-change-key'] = 'to-change-val-new'
            del data['to-remove-key']
            data['new-key'] = 'new-val'

    ctx = Context(
        SetCharm,
        meta={
            'name': 'charm-name',
            'peers': {relation_name: {'interface': 'interface-name'}},
        },
    )
    rel_in = PeerRelation(
        endpoint=relation_name,
        local_unit_data={
            'to-ignore-key': 'to-ignore-val',
            'to-change-key': 'to-change-val-original',
            'to-remove-key': 'to-remove-val',
        },
    )
    state = ctx.run(ctx.on.update_status(), State(relations={rel_in}))
    rel_out = state.get_relation(rel_in.id)
    assert rel_out.local_unit_data == {
        'to-ignore-key': 'to-ignore-val',
        'to-change-key': 'to-change-val-new',
        'new-key': 'new-val',
    }


@pytest.mark.parametrize(
    ('original_data', 'new_data', 'result_data'),
    [
        pytest.param(
            {},
            {'NEW-KEY-1': 'NEW-VAL-1', 'NEW-KEY-2': 'NEW-VAL-2'},
            {'NEW-KEY-1': 'NEW-VAL-1', 'NEW-KEY-2': 'NEW-VAL-2'},
            id='populate the relation data from scratch',
        ),
        pytest.param(
            {'old-key-1': 'old-val-1', 'old-key-2': 'old-val-2'},
            {},
            {'old-key-1': 'old-val-1', 'old-key-2': 'old-val-2'},
            id='make no changes',
        ),
        pytest.param(
            {'old-key-1': 'old-val-1', 'old-key-2': 'old-val-2'},
            {'NEW-KEY-1': 'NEW-VAL-1'},
            {
                'old-key-1': 'old-val-1',
                'old-key-2': 'old-val-2',
                'NEW-KEY-1': 'NEW-VAL-1',
            },
            id='insert a new key and value into existing relation data',
        ),
        pytest.param(
            {'old-key-1': 'old-val-1'},
            {'NEW-KEY-1': 'NEW-VAL-1', 'NEW-KEY-2': 'NEW-VAL-2'},
            {
                'old-key-1': 'old-val-1',
                'NEW-KEY-1': 'NEW-VAL-1',
                'NEW-KEY-2': 'NEW-VAL-2',
            },
            id='insert multiple new keys and values',
        ),
        pytest.param(
            {'old-key-1': 'old-val-1', 'old-key-2': 'old-val-2'},
            {'old-key-1': 'NEW-VAL-1'},
            {'old-key-1': 'NEW-VAL-1', 'old-key-2': 'old-val-2'},
            id='update an existing entry',
        ),
        pytest.param(
            {'old-key-1': 'old-val-1', 'old-key-2': 'old-val-2'},
            {'old-key-1': 'NEW-VAL-1', 'old-key-2': 'NEW-VAL-2'},
            {'old-key-1': 'NEW-VAL-1', 'old-key-2': 'NEW-VAL-2'},
            id='update multiple existing entries',
        ),
        pytest.param(
            {'old-key-1': 'old-val-1', 'old-key-2': 'old-val-2'},
            {
                'old-key-1': 'NEW-VAL-1',
                'old-key-2': 'NEW-VAL-2',
                'NEW-KEY-3': 'NEW-VAL-3',
            },
            {
                'old-key-1': 'NEW-VAL-1',
                'old-key-2': 'NEW-VAL-2',
                'NEW-KEY-3': 'NEW-VAL-3',
            },
            id='update multiple existing entries and add a new one',
        ),
        pytest.param(
            {'old-key-1': 'old-val-1', 'old-key-2': 'old-val-2'},
            {'old-key-1': ''},
            {'old-key-2': 'old-val-2'},
            id='delete an existing entry',
        ),
        pytest.param(
            {'old-key-1': 'old-val-1', 'old-key-2': 'old-val-2'},
            {'old-key-1': '', 'old-key-2': ''},
            {},
            id='delete multiple existing entries',
        ),
        pytest.param(
            {'old-key-1': 'old-val-1', 'old-key-2': 'old-val-2'},
            {'NEW-KEY-1': ''},
            {'old-key-1': 'old-val-1', 'old-key-2': 'old-val-2'},
            id='deleting a non-existing key has no effect',
        ),
        pytest.param(
            {'old-key-1': 'old-val-1', 'old-key-2': 'old-val-2'},
            {'old-key-1': '', 'old-key-2': '', 'NEW-KEY-1': ''},
            {},
            id='delete multiple existing entries and a non-existing key',
        ),
        pytest.param(
            {
                'old-key-1': 'old-val-1',
                'old-key-2': 'old-val-2',
                'old-key-3': 'old-val-3',
            },
            {'NEW-KEY-1': 'NEW-VAL-1', 'old-key-2': 'NEW-VAL-2', 'old-key-3': ''},
            {
                'old-key-1': 'old-val-1',
                'NEW-KEY-1': 'NEW-VAL-1',
                'old-key-2': 'NEW-VAL-2',
            },
            id='add a key, update another, and delete a third',
        ),
    ],
)
def test_relation_set_bulk_update(
    original_data: dict[str, str], new_data: dict[str, str], result_data: dict[str, str]
):
    relation_name = 'relation-name'

    class BulkCharm(ops.CharmBase):
        def __init__(self, framework: ops.Framework):
            super().__init__(framework)
            framework.observe(self.on.update_status, self._update_status)

        def _update_status(self, event: ops.EventBase):
            rel = self.model.get_relation(relation_name)
            assert rel is not None
            data = rel.data[self.unit]
            data.update(new_data)

    ctx = Context(
        BulkCharm,
        meta={
            'name': 'charm-name',
            'peers': {relation_name: {'interface': 'interface-name'}},
        },
    )
    rel_in = PeerRelation(endpoint=relation_name, local_unit_data=original_data)
    state = ctx.run(ctx.on.update_status(), State(relations={rel_in}))
    rel_out = state.get_relation(rel_in.id)
    assert rel_out.local_unit_data == result_data


@pytest.mark.parametrize(
    'evt_name',
    ('changed', 'broken', 'departed', 'joined', 'created'),
)
@pytest.mark.parametrize(
    'remote_app_name',
    ('remote', 'prometheus', 'aodeok123'),
)
def test_relation_events(evt_name: str, remote_app_name: str):
    relation = Relation(endpoint='foo', interface='foo', remote_app_name=remote_app_name)

    def callback(event: ops.EventBase):
        if not isinstance(event, ops.RelationEvent):
            return  # filter out collect status events

        if evt_name == 'broken':
            assert event.relation.app.name == remote_app_name
        else:
            rel = event.relation
            assert rel.app is not None
            assert rel.app.name == remote_app_name

    Charm._call = callback
    Charm.called = False

    trigger(
        State(
            relations={
                relation,
            },
        ),
        f'relation_{evt_name}',
        Charm,
        meta={
            'name': 'local',
            'requires': {
                'foo': {'interface': 'foo'},
            },
        },
    )


@pytest.mark.parametrize(
    'evt_name,has_unit',
    [
        ('changed', True),
        ('broken', False),
        ('departed', True),
        ('joined', True),
        ('created', False),
    ],
)
@pytest.mark.parametrize(
    'remote_app_name',
    ('remote', 'prometheus', 'aodeok123'),
)
@pytest.mark.parametrize(
    'remote_unit_id',
    (0, 1),
)
def test_relation_events_attrs(
    evt_name: str, has_unit: bool, remote_app_name: str, remote_unit_id: int
):
    relation = Relation(endpoint='foo', interface='foo', remote_app_name=remote_app_name)

    def callback(event: ops.EventBase):
        if isinstance(event, ops.CollectStatusEvent):
            return

        assert event.app  # type: ignore
        if not isinstance(event, ops.RelationCreatedEvent | ops.RelationBrokenEvent):
            assert event.unit  # type: ignore
        if isinstance(event, ops.RelationDepartedEvent):
            assert event.departing_unit

    Charm._call = callback
    Charm.called = False

    ctx = Context(
        charm_type=Charm,
        meta={
            'name': 'local',
            'requires': {
                'foo': {'interface': 'foo'},
            },
        },
    )
    state = State(relations={relation})
    kwargs: dict[str, Any] = {}
    if has_unit:
        kwargs['remote_unit'] = remote_unit_id
    event = getattr(ctx.on, f'relation_{evt_name}')(relation, **kwargs)
    ctx.run(event, state=state)


@pytest.mark.parametrize(
    'evt_name',
    ('changed', 'broken', 'departed', 'joined', 'created'),
)
@pytest.mark.parametrize(
    'remote_app_name',
    ('remote', 'prometheus', 'aodeok123'),
)
def test_relation_events_no_attrs(
    evt_name: str, remote_app_name: str, caplog: pytest.LogCaptureFixture
):
    relation = Relation(
        endpoint='foo',
        interface='foo',
        remote_app_name=remote_app_name,
        remote_units_data={0: {}, 1: {}},  # 2 units
    )

    def callback(event: ops.EventBase):
        if isinstance(event, ops.CollectStatusEvent):
            return

        assert event.app  # type: ignore  # that's always present
        # .unit is always None for created and broken.
        if isinstance(event, ops.RelationCreatedEvent | ops.RelationBrokenEvent):
            assert event.unit is None
        else:
            assert event.unit  # type: ignore
        assert (evt_name == 'departed') is bool(getattr(event, 'departing_unit', False))

    Charm._call = callback
    Charm.called = False

    trigger(
        State(
            relations={
                relation,
            },
        ),
        f'relation_{evt_name}',
        Charm,
        meta={
            'name': 'local',
            'requires': {
                'foo': {'interface': 'foo'},
            },
        },
    )

    if evt_name not in ('created', 'broken'):
        assert 'remote unit ID unset, and multiple remote unit IDs are present' in caplog.text


def test_relation_default_unit_data_regular():
    relation = Relation('baz')
    assert relation.local_unit_data == {}
    assert relation.remote_units_data == {0: {}}


def test_relation_default_unit_data_sub():
    relation = SubordinateRelation('baz')
    assert relation.local_unit_data == {}
    assert relation.remote_unit_data == {}


def test_relation_default_unit_data_peer():
    relation = PeerRelation('baz')
    assert relation.local_unit_data == {}


@pytest.mark.parametrize('evt_name', ('broken', 'created'))
def test_relation_events_no_remote_units(evt_name: str, caplog: pytest.LogCaptureFixture):
    relation = Relation(
        endpoint='foo',
        interface='foo',
        remote_units_data={},  # no units
    )

    def callback(event: ops.EventBase):
        if isinstance(event, ops.CollectStatusEvent):
            return

        assert event.app  # type: ignore  # that's always present
        assert not event.unit  # type: ignore

    Charm._call = callback
    Charm.called = False

    trigger(
        State(
            relations={
                relation,
            },
        ),
        f'relation_{evt_name}',
        Charm,
        meta={
            'name': 'local',
            'requires': {
                'foo': {'interface': 'foo'},
            },
        },
    )

    if evt_name not in ('created', 'broken'):
        assert 'remote unit ID unset; no remote unit data present' in caplog.text


@pytest.mark.parametrize('data', (set[str](), {}, [], (), 1, 1.0, None, b''))
def test_relation_unit_data_bad_types(data: object):
    with pytest.raises(StateValidationError):
        Relation(endpoint='foo', interface='foo', remote_units_data={0: {'a': data}})  # type: ignore


@pytest.mark.parametrize('data', (set[str](), {}, [], (), 1, 1.0, None, b''))
def test_relation_app_data_bad_types(data: object):
    with pytest.raises(StateValidationError):
        Relation(endpoint='foo', interface='foo', local_app_data={'a': data})  # type: ignore


@pytest.mark.parametrize(
    'evt_name',
    ('changed', 'broken', 'departed', 'joined', 'created'),
)
@pytest.mark.parametrize(
    'relation',
    (
        Relation('a', remote_units_data={0: {}}),
        PeerRelation('b', peers_data={1: {}}),
        SubordinateRelation('c'),
    ),
)
def test_relation_event_trigger(relation: RelationBase, evt_name: str):
    meta = {
        'name': 'mycharm',
        'requires': {'a': {'interface': 'i1'}},
        'provides': {
            'c': {
                'interface': 'i3',
                # this is a subordinate relation.
                'scope': 'container',
            }
        },
        'peers': {'b': {'interface': 'i2'}},
    }
    trigger(
        State(relations={relation}),
        f'relation_{evt_name}',
        Charm,
        meta=meta,
    )


def test_trigger_sub_relation():
    meta = {
        'name': 'mycharm',
        'provides': {
            'foo': {
                'interface': 'bar',
                # this is a subordinate relation.
                'scope': 'container',
            }
        },
    }

    sub1 = SubordinateRelation('foo', remote_unit_data={'1': '2'}, remote_app_name='primary1')
    sub2 = SubordinateRelation('foo', remote_unit_data={'3': '4'}, remote_app_name='primary2')

    def post_event(charm: ops.CharmBase):
        b_relations = charm.model.relations['foo']
        assert len(b_relations) == 2
        for relation in b_relations:
            assert len(relation.units) == 1

    trigger(
        State(relations={sub1, sub2}),
        'update_status',
        Charm,
        meta=meta,
        post_event=post_event,
    )


def test_subordinate_relation_large_remote_unit_id():
    # Small ints are interned, so an identity comparison only fails above 256.
    meta = {'name': 'local', 'requires': {'foo': {'interface': 'foo', 'scope': 'container'}}}
    relation = SubordinateRelation('foo', remote_unit_id=1000, remote_unit_data={'k': 'v'})

    def post_event(charm: ops.CharmBase):
        rel = charm.model.get_relation('foo')
        assert rel is not None
        (unit,) = rel.units
        assert unit.name == 'remote/1000'
        assert rel.data[unit]['k'] == 'v'

    trigger(State(relations={relation}), 'update_status', Charm, meta=meta, post_event=post_event)


def test_cannot_instantiate_relationbase():
    with pytest.raises(RuntimeError):
        RelationBase('')


def test_relation_ids():
    from scenario.state import _next_relation_id_counter

    initial_id = _next_relation_id_counter
    for i in range(10):
        rel = Relation('foo')
        assert rel.id == initial_id + i


def test_broken_relation_not_in_model_relations():
    rel = Relation('foo')

    ctx = Context(Charm, meta={'name': 'local', 'requires': {'foo': {'interface': 'foo'}}})
    with ctx(ctx.on.relation_broken(rel), state=State(relations={rel})) as mgr:
        charm = mgr.charm

        assert charm.model.get_relation('foo') is None
        assert charm.model.relations['foo'] == []


def test_get_relation_when_missing():
    class MissingCharm(ops.CharmBase):
        relation: ops.Relation | None

        def __init__(self, framework: ops.Framework):
            super().__init__(framework)
            framework.observe(self.on.update_status, self._on_update_status)
            framework.observe(self.on.config_changed, self._on_config_changed)
            self.relation = None

        def _on_update_status(self, _: ops.EventBase):
            self.relation = self.model.get_relation('foo')

        def _on_config_changed(self, _: ops.EventBase):
            relation_id = self.config['relation-id']
            assert isinstance(relation_id, int)
            self.relation = self.model.get_relation('foo', relation_id)

    ctx = Context(
        MissingCharm,
        meta={'name': 'foo', 'requires': {'foo': {'interface': 'foo'}}},
        config={'options': {'relation-id': {'type': 'int', 'description': 'foo'}}},
    )
    # There should be no error if the relation is missing - get_relation returns
    # None in that case.
    with ctx(ctx.on.update_status(), State()) as mgr:
        mgr.run()
        assert mgr.charm.relation is None

    # There should also be no error if the relation is present, of course.
    rel = Relation('foo')
    with ctx(ctx.on.update_status(), State(relations={rel})) as mgr:
        mgr.run()
        assert mgr.charm.relation is not None
        assert mgr.charm.relation.id == rel.id

    # If a relation that doesn't exist is requested, that should also not raise
    # an error.
    with ctx(ctx.on.config_changed(), State(config={'relation-id': 42})) as mgr:
        mgr.run()
        rel = mgr.charm.relation
        assert rel is not None
        assert rel.id == 42
        assert not rel.active

    # If there's no defined relation with the name, then get_relation raises KeyError.
    ctx = Context(MissingCharm, meta={'name': 'foo'})
    with pytest.raises((KeyError, UncaughtCharmError)) as exc:
        ctx.run(ctx.on.update_status(), State())
    assert isinstance(exc.value, KeyError) or isinstance(exc.value.__cause__, KeyError)


@pytest.mark.parametrize('klass', (Relation, PeerRelation, SubordinateRelation))
def test_relation_positional_arguments(klass: type[RelationBase]):
    with pytest.raises(TypeError):
        klass('foo', 'bar', None)  # type: ignore


def test_relation_default_values():
    expected_id = _next_relation_id(update=False)
    endpoint = 'database'
    interface = 'postgresql'
    relation = Relation(endpoint, interface)
    assert relation.id == expected_id
    assert relation.endpoint == endpoint
    assert relation.interface == interface
    assert relation.local_app_data == {}
    assert relation.local_unit_data == {}
    assert relation.remote_app_name == 'remote'
    assert relation.limit == 1
    assert relation.remote_app_data == {}
    assert relation.remote_units_data == {0: {}}


def test_subordinate_relation_default_values():
    expected_id = _next_relation_id(update=False)
    endpoint = 'database'
    interface = 'postgresql'
    relation = SubordinateRelation(endpoint, interface)
    assert relation.id == expected_id
    assert relation.endpoint == endpoint
    assert relation.interface == interface
    assert relation.local_app_data == {}
    assert relation.local_unit_data == {}
    assert relation.remote_app_name == 'remote'
    assert relation.remote_unit_id == 0
    assert relation.remote_app_data == {}
    assert relation.remote_unit_data == {}


def test_peer_relation_default_values():
    expected_id = _next_relation_id(update=False)
    endpoint = 'peers'
    interface = 'shared'
    relation = PeerRelation(endpoint, interface)
    assert relation.id == expected_id
    assert relation.endpoint == endpoint
    assert relation.interface == interface
    assert relation.local_app_data == {}
    assert relation.local_unit_data == {}
    assert relation.peers_data == {}


def test_relation_remote_model():
    class RemoteCharm(ops.CharmBase):
        remote_model_uuid: str

        def __init__(self, framework: ops.Framework):
            super().__init__(framework)
            framework.observe(self.on.start, self._on_start)

        def _on_start(self, event: ops.EventBase):
            relation = self.model.get_relation('foo')
            assert relation is not None
            self.remote_model_uuid = relation.remote_model.uuid

    ctx = Context(RemoteCharm, meta={'name': 'foo', 'requires': {'foo': {'interface': 'foo'}}})
    state = State(relations={Relation('foo')})
    with ctx(ctx.on.start(), state) as mgr:
        mgr.run()
        assert mgr.charm.remote_model_uuid
        assert mgr.charm.remote_model_uuid == mgr.charm.model.uuid

    state = State(relations={Relation('foo', remote_model_uuid='UUID')})
    with ctx(ctx.on.start(), state) as mgr:
        mgr.run()
        assert mgr.charm.remote_model_uuid == 'UUID'
        assert mgr.charm.remote_model_uuid != mgr.charm.model.uuid


def test_peer_relation_units_does_not_contain_this_unit():
    relation_name = 'relation-name'

    class PeerCharm(ops.CharmBase):
        def __init__(self, framework: ops.Framework):
            super().__init__(framework)
            framework.observe(self.on.update_status, self._update_status)

        def _update_status(self, _: ops.EventBase):
            rel = self.model.get_relation(relation_name)
            assert rel is not None
            assert self.unit not in rel.units
            data = rel.data[self.unit]
            data['this-unit'] = str(self.unit)

    ctx = Context(
        PeerCharm,
        meta={
            'name': 'charm-name',
            'peers': {relation_name: {'interface': 'interface-name'}},
        },
    )
    rel_in = PeerRelation(
        endpoint=relation_name,
    )
    state = ctx.run(ctx.on.update_status(), State(relations={rel_in}))
    rel_out = state.get_relation(rel_in.id)
    assert rel_out.local_unit_data.get('this-unit') == '<ops.model.Unit charm-name/0>'


class UnitsCharm(ops.CharmBase):
    seen: ClassVar[dict[str, Any]] = {}

    def __init__(self, framework: ops.Framework):
        super().__init__(framework)
        for endpoint in ('db', 'other', 'peers', 'sub'):
            framework.observe(self.on[endpoint].relation_departed, self._record)
            framework.observe(self.on[endpoint].relation_broken, self._record)

    def _record(self, event: ops.RelationDepartedEvent | ops.RelationBrokenEvent):
        seen = UnitsCharm.seen
        seen['units'] = sorted(unit.name for unit in event.relation.units)
        # ops keeps a departing remote unit's data readable, but not a peer's.
        if event.unit is not None and event.unit in event.relation.data:
            seen['departing_data'] = event.relation.data[event.unit]['k']
        other = self.model.get_relation('other')
        if other is not None:
            seen['other_units'] = sorted(unit.name for unit in other.units)


_UNITS_META = {
    'name': 'local',
    'requires': {
        'db': {'interface': 'db'},
        'other': {'interface': 'other'},
        'sub': {'interface': 'sub', 'scope': 'container'},
    },
    'peers': {'peers': {'interface': 'peers'}},
}


def test_relation_departed_does_not_list_the_departing_unit():
    # Juju removes the departing unit from relation-list before it runs
    # relation-departed, but its data is still readable.
    UnitsCharm.seen = {}
    rel = Relation('db', remote_units_data={0: {'k': 'a'}, 1: {'k': 'b'}})
    other = Relation('other', remote_units_data={0: {}, 1: {}})
    ctx = Context(UnitsCharm, meta=_UNITS_META)
    ctx.run(
        ctx.on.relation_departed(rel, remote_unit=1, departing_unit=1),
        State(relations={rel, other}),
    )
    assert UnitsCharm.seen == {
        'units': ['remote/0'],
        'departing_data': 'b',
        # Other relations are not affected.
        'other_units': ['remote/0', 'remote/1'],
    }


def test_peer_relation_departed_does_not_list_the_departing_unit():
    UnitsCharm.seen = {}
    rel = PeerRelation('peers', peers_data={1: {'k': 'a'}, 2: {'k': 'b'}})
    ctx = Context(UnitsCharm, meta=_UNITS_META)
    ctx.run(ctx.on.relation_departed(rel, remote_unit=2, departing_unit=2), State(relations={rel}))
    assert UnitsCharm.seen == {'units': ['local/1']}


class DepartingCharm(ops.CharmBase):
    seen: ClassVar[dict[str, Any]] = {}

    def __init__(self, framework: ops.Framework):
        super().__init__(framework)
        for endpoint in ('db', 'peers'):
            framework.observe(self.on[endpoint].relation_departed, self._on_departed)

    def _on_departed(self, event: ops.RelationDepartedEvent):
        DepartingCharm.seen = {
            'remote': event.unit.name if event.unit else None,
            'departing': event.departing_unit.name if event.departing_unit else None,
            'units': sorted(unit.name for unit in event.relation.units),
        }


def test_relation_departed_defaults_the_remote_unit_to_the_departing_unit():
    # Juju sets JUJU_REMOTE_UNIT and JUJU_DEPARTING_UNIT to the same unit when a remote unit
    # departs, so a test that only passes the departing unit gets that as the remote unit too.
    DepartingCharm.seen = {}
    rel = Relation('db', remote_units_data={1: {}, 0: {}})
    ctx = Context(DepartingCharm, meta=_UNITS_META)
    ctx.run(ctx.on.relation_departed(rel, departing_unit=0), State(relations={rel}))
    assert DepartingCharm.seen == {
        'remote': 'remote/0',
        'departing': 'remote/0',
        'units': ['remote/1'],
    }


def test_peer_relation_departed_by_this_unit_keeps_a_remote_peer_as_the_remote_unit():
    # When this unit is the one departing a peer relation, it isn't a remote unit.
    DepartingCharm.seen = {}
    rel = PeerRelation('peers', peers_data={1: {}, 2: {}})
    ctx = Context(DepartingCharm, meta=_UNITS_META)
    ctx.run(ctx.on.relation_departed(rel, departing_unit=0), State(relations={rel}))
    assert DepartingCharm.seen == {
        'remote': 'local/1',
        'departing': 'local/0',
        'units': ['local/2'],
    }


def test_relation_broken_lists_no_units():
    # Juju departs every remaining unit before it runs relation-broken.
    UnitsCharm.seen = {}
    rel = Relation('db', remote_units_data={0: {}, 1: {}})
    other = Relation('other', remote_units_data={0: {}})
    ctx = Context(UnitsCharm, meta=_UNITS_META)
    ctx.run(ctx.on.relation_broken(rel), State(relations={rel, other}))
    assert UnitsCharm.seen == {'units': [], 'other_units': ['remote/0']}


@pytest.mark.parametrize('event_name', ['departed', 'broken'])
def test_subordinate_relation_lists_no_units_when_the_principal_leaves(event_name: str):
    UnitsCharm.seen = {}
    rel = SubordinateRelation('sub', remote_unit_data={'k': 'a'})
    other = Relation('other', remote_units_data={0: {}})
    ctx = Context(UnitsCharm, meta=_UNITS_META)
    if event_name == 'departed':
        event = ctx.on.relation_departed(rel, remote_unit=0, departing_unit=0)
        expected = {'units': [], 'departing_data': 'a', 'other_units': ['remote/0']}
    else:
        event = ctx.on.relation_broken(rel)
        expected = {'units': [], 'other_units': ['remote/0']}
    ctx.run(event, State(relations={rel, other}))
    assert UnitsCharm.seen == expected

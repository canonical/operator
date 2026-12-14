# Copyright 2023 Canonical Ltd.
# See LICENSE file for licensing details.

from __future__ import annotations

import typing
from collections.abc import Mapping

import pytest
from scenario import Context
from scenario.state import Container, Event, Relation, State

import ops

from ..helpers import trigger

CHARM_CALLED = 0


@pytest.fixture(scope='function')
def mycharm() -> type[ops.CharmBase]:
    class MyCharm(ops.CharmBase):
        META: Mapping[str, typing.Any] = {
            'name': 'mycharm',
            'requires': {'foo': {'interface': 'bar'}},
            'containers': {'foo': {'type': 'oci-image'}},
        }
        defer_next = 0
        captured: typing.ClassVar[list[ops.EventBase]] = []

        def __init__(self, framework: ops.Framework):
            super().__init__(framework)
            for evt in self.on.events().values():
                if issubclass(evt.event_type, ops.LifecycleEvent):
                    continue

                self.framework.observe(evt, self._on_event)

        def _on_event(self, event: ops.EventBase):
            self.captured.append(event)
            if self.defer_next > 0:
                self.defer_next -= 1
                event.defer()

    return MyCharm


def test_defer(mycharm: type[ops.CharmBase]):
    mycharm.defer_next = True  # type: ignore
    out = trigger(State(), 'start', mycharm, meta=mycharm.META)  # type: ignore
    assert len(out.deferred) == 1
    assert out.deferred[0].name == 'start'


def test_deferred_evt_emitted(mycharm: type[ops.CharmBase]):
    mycharm.defer_next = 2  # type: ignore

    out = trigger(
        State(deferred=[Event('update_status').deferred(handler=mycharm._on_event)]),  # type: ignore
        'start',
        mycharm,
        meta=mycharm.META,  # type: ignore
    )

    # we deferred the first 2 events we saw: update-status, start.
    update_status, start = out.deferred
    assert start.name == 'start'
    assert update_status.name == 'update_status'

    # we saw start and update-status.
    upstat, start = mycharm.captured  # type: ignore
    assert isinstance(upstat, ops.UpdateStatusEvent)
    assert isinstance(start, ops.StartEvent)


def test_deferred_relation_event(mycharm: type[ops.CharmBase]):
    mycharm.defer_next = 2  # type: ignore

    rel = Relation(endpoint='foo', remote_app_name='remote')

    out = trigger(
        State(
            relations={rel},
            deferred=[
                Event('foo_relation_changed', _relation=rel).deferred(
                    handler=mycharm._on_event,  # type: ignore
                )
            ],
        ),
        'start',
        mycharm,
        meta=mycharm.META,  # type: ignore
    )

    # we deferred the first 2 events we saw: relation-changed, start.
    relation_changed, start = out.deferred
    assert relation_changed.name == 'foo_relation_changed'
    assert start.name == 'start'

    # we saw start and relation-changed.
    relation_changed, start = mycharm.captured  # type: ignore
    assert isinstance(relation_changed, ops.RelationChangedEvent)
    assert isinstance(start, ops.StartEvent)


def test_deferred_relation_event_from_relation(mycharm: type[ops.CharmBase]):
    ctx = Context(mycharm, meta=mycharm.META)  # type: ignore
    mycharm.defer_next = 2  # type: ignore
    rel = Relation(endpoint='foo', remote_app_name='remote')
    out = trigger(
        State(
            relations={rel},
            deferred=[
                ctx.on.relation_changed(rel, remote_unit=1).deferred(handler=mycharm._on_event)  # type: ignore
            ],
        ),
        'start',
        mycharm,
        meta=mycharm.META,  # type: ignore
    )

    # we deferred the first 2 events we saw: foo_relation_changed, start.
    relation_changed, start = out.deferred
    assert relation_changed.name == 'foo_relation_changed'
    assert relation_changed.snapshot_data == {
        'relation_name': rel.endpoint,
        'relation_id': rel.id,
        'app_name': 'remote',
        'unit_name': 'remote/1',
    }
    assert start.name == 'start'

    # we saw start and foo_relation_changed.
    relation_changed, start = mycharm.captured  # type: ignore
    assert isinstance(relation_changed, ops.RelationChangedEvent)
    assert isinstance(start, ops.StartEvent)


@pytest.mark.parametrize(
    'remote_unit,expected',
    [
        (1, 'remote/1'),
        (0, 'remote/0'),
        (None, None),
    ],
)
def test_deferred_relation_event_remote_unit(
    mycharm: type[ops.CharmBase],
    remote_unit: int | None,
    expected: str | None,
):
    ctx = Context(mycharm, meta=mycharm.META)  # type: ignore
    rel = Relation(endpoint='foo', remote_app_name='remote')
    deferred = ctx.on.relation_changed(rel, remote_unit=remote_unit).deferred(
        handler=mycharm._on_event  # type: ignore
    )
    ctx.run(ctx.on.update_status(), State(relations={rel}, deferred=[deferred]))

    relation_changed, _ = mycharm.captured  # type: ignore
    assert isinstance(relation_changed, ops.RelationChangedEvent)
    if expected is None:
        assert relation_changed.unit is None
    else:
        assert relation_changed.unit is not None
        assert relation_changed.unit.name == expected


@pytest.mark.parametrize(
    'remote_unit,departing_unit,expected',
    [
        (1, 2, 'remote/2'),
        (1, None, 'remote/1'),
        (0, None, 'remote/0'),
        (None, None, None),
    ],
)
def test_deferred_relation_departed_departing_unit(
    mycharm: type[ops.CharmBase],
    remote_unit: int | None,
    departing_unit: int | None,
    expected: str | None,
):
    ctx = Context(mycharm, meta=mycharm.META)  # type: ignore
    rel = Relation(endpoint='foo', remote_app_name='remote')
    deferred = ctx.on.relation_departed(
        rel, remote_unit=remote_unit, departing_unit=departing_unit
    ).deferred(handler=mycharm._on_event)  # type: ignore
    ctx.run(ctx.on.update_status(), State(relations={rel}, deferred=[deferred]))

    relation_departed, _ = mycharm.captured  # type: ignore
    assert isinstance(relation_departed, ops.RelationDepartedEvent)
    if expected is None:
        assert relation_departed.departing_unit is None
    else:
        assert relation_departed.departing_unit is not None
        assert relation_departed.departing_unit.name == expected


def test_deferred_workload_event(mycharm: type[ops.CharmBase]):
    mycharm.defer_next = 2  # type: ignore

    ctr = Container('foo')

    out = trigger(
        State(
            containers={ctr},
            deferred=[
                Event('foo_pebble_ready', _container=ctr).deferred(handler=mycharm._on_event)  # type: ignore
            ],
        ),
        'start',
        mycharm,
        meta=mycharm.META,  # type: ignore
    )

    # we deferred the first 2 events we saw: foo_pebble_ready, start.
    pebble_ready, start = out.deferred
    assert pebble_ready.name == 'foo_pebble_ready'
    assert start.name == 'start'

    # we saw start and foo_pebble_ready.
    ready, start = mycharm.captured  # type: ignore
    assert isinstance(ready, ops.WorkloadEvent)
    assert isinstance(start, ops.StartEvent)


def test_deferred_workload_event_hyphenated_container_name():
    """A deferred event for a hyphenated container name must be re-emitted.

    Regression test: the deferred handle path must use the Python-attribute
    form of the event name (``workload_a_pebble_ready``), not the verbatim
    container name, or ops silently drops the notice.
    """
    captured: list[ops.EventBase] = []

    class HyphenatedCharm(ops.CharmBase):
        META: typing.ClassVar[dict[str, typing.Any]] = {
            'name': 'dashcharm',
            'containers': {'workload-a': {}},
            'requires': {'foo-bar': {'interface': 'baz'}},
        }

        def __init__(self, framework: ops.Framework):
            super().__init__(framework)
            framework.observe(self.on['workload-a'].pebble_ready, self._on_event)
            framework.observe(self.on['foo-bar'].relation_changed, self._on_event)
            framework.observe(self.on.update_status, self._on_event)

        def _on_event(self, event: ops.EventBase):
            captured.append(event)

    ctx = Context(HyphenatedCharm, meta=HyphenatedCharm.META)
    container = Container('workload-a', can_connect=True)
    relation = Relation('foo-bar')
    deferred_ready = ctx.on.pebble_ready(container).deferred(handler=HyphenatedCharm._on_event)
    assert deferred_ready.handle_path == 'HyphenatedCharm/on/workload_a_pebble_ready[1]'
    deferred_changed = ctx.on.relation_changed(relation).deferred(
        handler=HyphenatedCharm._on_event
    )
    state_in = State(
        containers={container},
        relations={relation},
        deferred=[deferred_ready, deferred_changed],
    )

    state_out = ctx.run(ctx.on.update_status(), state_in)

    assert [e.handle.kind for e in captured] == [
        'workload_a_pebble_ready',
        'foo_bar_relation_changed',
        'update_status',
    ]
    assert not state_out.deferred


def test_defer_reemit_lifecycle_event(mycharm: type[ops.CharmBase]):
    ctx = Context(mycharm, meta=mycharm.META, capture_deferred_events=True)  # type: ignore

    mycharm.defer_next = 1  # type: ignore
    state_1 = ctx.run(ctx.on.update_status(), State())

    mycharm.defer_next = 0  # type: ignore
    state_2 = ctx.run(ctx.on.start(), state_1)

    assert [type(e).__name__ for e in ctx.emitted_events] == [
        'UpdateStatusEvent',
        'UpdateStatusEvent',
        'StartEvent',
    ]
    assert len(state_1.deferred) == 1
    assert not state_2.deferred


def test_defer_reemit_relation_event(mycharm: type[ops.CharmBase]):
    ctx = Context(mycharm, meta=mycharm.META, capture_deferred_events=True)  # type: ignore

    rel = Relation('foo')
    mycharm.defer_next = 1  # type: ignore
    state_1 = ctx.run(ctx.on.relation_created(rel), State(relations={rel}))

    mycharm.defer_next = 0  # type: ignore
    state_2 = ctx.run(ctx.on.start(), state_1)

    assert [type(e).__name__ for e in ctx.emitted_events] == [
        'RelationCreatedEvent',
        'RelationCreatedEvent',
        'StartEvent',
    ]
    assert len(state_1.deferred) == 1
    assert not state_2.deferred


class CustomEventWithArgs(ops.EventBase):
    arg0: str
    arg1: int

    def __init__(self, handle: ops.Handle, arg0: str = '', arg1: int = 0):
        super().__init__(handle)
        self.arg0 = arg0
        self.arg1 = arg1

    def snapshot(self):
        base = super().snapshot()
        base.update({'arg0': self.arg0, 'arg1': self.arg1})
        return base

    def restore(self, snapshot: dict[str, typing.Any]):
        super().restore(snapshot)
        self.arg0 = snapshot['arg0']
        self.arg1 = snapshot['arg1']


class CustomEvents(ops.ObjectEvents):
    foo_changed = ops.EventSource(CustomEventWithArgs)


class MyConsumer(ops.Object):
    on = CustomEvents()

    def __init__(self, charm: ops.CharmBase):
        super().__init__(charm, 'my-consumer')


def test_defer_custom_event(mycharm: type[ops.CharmBase]):
    class MyCharm(mycharm):
        def __init__(self, framework: ops.Framework):
            super().__init__(framework)
            self.consumer = MyConsumer(self)
            framework.observe(self.consumer.on.foo_changed, self._on_event)  # type: ignore

    ctx = Context(MyCharm, meta=mycharm.META, capture_deferred_events=True)  # type: ignore

    mycharm.defer_next = 1  # type: ignore
    state_1 = ctx.run(
        ctx.on.custom(typing.cast('typing.Any', MyConsumer.on).foo_changed, 'foo', 28), State()
    )
    assert [type(e).__name__ for e in ctx.emitted_events] == ['CustomEventWithArgs']
    assert ctx.emitted_events[0].snapshot() == {'arg0': 'foo', 'arg1': 28}
    assert len(state_1.deferred) == 1

    mycharm.defer_next = 0  # type: ignore
    state_2 = ctx.run(ctx.on.start(), state_1)
    assert [type(e).__name__ for e in ctx.emitted_events] == [
        'CustomEventWithArgs',
        'CustomEventWithArgs',
        'StartEvent',
    ]
    assert (
        ctx.emitted_events[0].snapshot()
        == ctx.emitted_events[1].snapshot()
        == {'arg0': 'foo', 'arg1': 28}
    )
    assert not state_2.deferred


class WorkloadEvents(ops.ObjectEvents):
    workload_started = ops.EventSource(CustomEventWithArgs)


def test_defer_custom_event_without_on():
    """Custom events are re-emitted even when the handle path has no ``on/``.

    ops re-emits every deferred notice, whatever the event's handle path, so
    an event from an ``ObjectEvents`` created with a key, or from an
    ``EventSource`` directly on the charm, must survive into the next run.
    """
    captured: list[CustomEventWithArgs] = []
    defer = True

    class MyCharm(ops.CharmBase):
        restart_workload = ops.EventSource(CustomEventWithArgs)

        def __init__(self, framework: ops.Framework):
            super().__init__(framework)
            self.workload_events = WorkloadEvents(self, 'workload_events')
            framework.observe(self.on.start, self._on_start)
            framework.observe(self.workload_events.workload_started, self._on_custom)
            framework.observe(self.restart_workload, self._on_custom)

        def _on_start(self, event: ops.StartEvent):
            self.workload_events.workload_started.emit('started', 1)
            self.restart_workload.emit('restart', 2)

        def _on_custom(self, event: CustomEventWithArgs):
            captured.append(event)
            if defer:
                event.defer()

    ctx = Context(MyCharm, meta={'name': 'mycharm'})
    state_1 = ctx.run(ctx.on.start(), State())
    assert [e.handle_path for e in state_1.deferred] == [
        'MyCharm/on[workload_events]/workload_started[2]',
        'MyCharm/restart_workload[3]',
    ]
    assert [e.name for e in state_1.deferred] == ['workload_started', 'restart_workload']
    assert [e.snapshot_data for e in state_1.deferred] == [
        {'arg0': 'started', 'arg1': 1},
        {'arg0': 'restart', 'arg1': 2},
    ]
    assert {s.name for s in state_1.stored_states} == {'_stored'}

    defer = False
    captured.clear()
    state_2 = ctx.run(ctx.on.update_status(), state_1)
    assert [(e.handle.kind, e.arg0, e.arg1) for e in captured] == [
        ('workload_started', 'started', 1),
        ('restart_workload', 'restart', 2),
    ]
    assert not state_2.deferred


def _plain_function(event: ops.EventBase):
    pass


def test_deferred_handler_must_be_a_method():
    with pytest.raises(ValueError, match='must be a method'):
        Event('start').deferred(handler=_plain_function)


def test_deferred_handler_must_not_be_a_nested_function():
    def nested(event: ops.EventBase):
        pass

    with pytest.raises(ValueError, match='must be a method'):
        Event('start').deferred(handler=nested)


def test_deferred_handler_can_be_a_method_of_a_nested_class():
    class NestedCharm(ops.CharmBase):
        def _on_start(self, event: ops.EventBase):
            pass

    deferred = Event('start').deferred(handler=NestedCharm._on_start)
    assert deferred.handle_path == 'NestedCharm/on/start[1]'
    assert deferred.observer == '_on_start'

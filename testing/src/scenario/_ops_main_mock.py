# Copyright 2023 Canonical Ltd.
# See LICENSE file for licensing details.

from __future__ import annotations

import dataclasses
import functools
import inspect
import logging
import marshal
import re
import sys
import warnings
from collections.abc import Iterator, Sequence
from typing import TYPE_CHECKING, Any, Generic, TypeVar, cast

import ops
import ops.storage
from ops._main import _Abort, _Dispatcher, _Manager
from ops._main import logger as ops_logger
from ops.log import JujuLogHandler, _get_juju_log_and_app_id

from .context import Context
from .errors import BadOwnerPath, NoObserverError
from .logger import logger as scenario_logger
from .mocking import _MockModelBackend
from .state import (
    CharmType,
    Container,
    DeferredEvent,
    RelationBase,
    Secret,
    Storage,
    StoredState,
)

if TYPE_CHECKING:  # pragma: no cover
    from opentelemetry.sdk.trace import ReadableSpan

    from .state import Event, State, _CharmSpec

STORED_STATE_REGEX = re.compile(
    r'((?P<owner_path>.*)\/)?(?P<_data_type_name>\D+)\[(?P<name>.*)\]',
)

logger = scenario_logger.getChild('ops_main_mock')

_T = TypeVar('_T')

# pyright: reportPrivateUsage=false


class UnitStateDB:
    """Wraps the unit-state database with convenience methods for adjusting the state."""

    def __init__(self, underlying_store: ops.storage.SQLiteStorage):
        self._db = underlying_store

    def get_stored_states(self) -> frozenset[StoredState]:
        """Load any StoredState data structures from the db."""
        db = self._db
        stored_states: set[StoredState] = set()
        # Every event snapshot has at least one notice, so skipping those leaves
        # only stored state.
        event_paths = {event_path for event_path, _, _ in db.notices()}
        for handle_path in db.list_snapshots():
            if handle_path in event_paths:
                continue
            if match := STORED_STATE_REGEX.match(handle_path):
                stored_state_snapshot = db.load_snapshot(handle_path)
                kwargs = match.groupdict()
                sst = StoredState(content=stored_state_snapshot, **kwargs)
                stored_states.add(sst)

        return frozenset(stored_states)

    def get_deferred_events(self) -> list[DeferredEvent]:
        """Load any DeferredEvent data structures from the db."""
        db = self._db
        deferred: list[DeferredEvent] = []
        # ops re-emits every notice, in the order they were deferred, so don't
        # filter on the event regex or go via the snapshots.
        for handle, owner, observer in db.notices():
            try:
                snapshot_data = db.load_snapshot(handle)
            except ops.storage.NoSnapshotError:
                snapshot_data: dict[str, Any] = {}

            event = DeferredEvent(
                handle_path=handle,
                owner=owner,
                observer=observer,
                snapshot_data=snapshot_data,
            )
            deferred.append(event)

        return deferred

    def apply_state(self, state: State):
        """Add DeferredEvent and StoredState from this State instance to the storage."""
        db = self._db
        for event in state.deferred:
            db.save_notice(event.handle_path, event.owner, event.observer)
            try:
                marshal.dumps(event.snapshot_data)
            except ValueError as e:
                raise ValueError(
                    f'unable to save the data for {event}, it must contain only simple types.',
                ) from e
            db.save_snapshot(event.handle_path, event.snapshot_data)

        for stored_state in state.stored_states:
            db.save_snapshot(stored_state._handle_path, stored_state.content)


def _stored_attrs_of_type(obj: object, attr_type: type[_T]) -> Iterator[_T]:
    """Yield the attributes of obj whose stored value is of attr_type, without running getters."""
    for name in dir(obj):
        if isinstance(inspect.getattr_static(obj, name, None), attr_type):
            # Use getattr so that descriptors such as ObjectEvents bind to obj.
            yield getattr(obj, name)


def _computed_attrs_of_type(obj: object, attr_type: type[_T]) -> Iterator[_T]:
    """Yield the attributes of obj of attr_type that are only reachable by running a getter."""
    for name in dir(obj):
        if isinstance(inspect.getattr_static(obj, name, None), attr_type):
            continue
        try:
            attr = getattr(obj, name)
        except Exception:  # ruff: ignore[try-except-continue]
            # A getter that raises can't be the event source, so it shouldn't
            # stop the search from reaching one that is.
            continue
        if isinstance(attr, attr_type):
            yield attr


class Ops(_Manager, Generic[CharmType]):
    """Class to manage stepping through ops setup, event emission and framework commit."""

    charm: CharmType

    def __init__(
        self,
        state: State,
        event: Event,
        context: Context[CharmType],
        charm_spec: _CharmSpec[CharmType],
        juju_context: ops.JujuContext,
    ):
        self.state = state
        self.event = event
        self.context = context
        self.charm_spec = charm_spec
        self.store = None
        self.captured_events: list[ops.EventBase] = []
        self.trace_data: Sequence[ReadableSpan] = ()

        try:
            import ops_tracing._mock  # break circular import

            self._tracing_mock = ops_tracing._mock.patch_tracing()
            self._tracing_exporter = self._tracing_mock.__enter__()
        except ImportError:
            self._tracing_mock = None
            self._tracing_exporter = None

        self._aborted_in_init = False
        try:
            model_backend = _MockModelBackend(
                state=state,
                event=event,
                context=context,
                charm_spec=charm_spec,
                juju_context=juju_context,
            )
            super().__init__(self.charm_spec.charm_type, model_backend, juju_context=juju_context)
        except _Abort as e:
            # ops.main() treats _Abort(0) from the charm's __init__ (for example, from
            # load_config(errors='blocked')) as a clean exit: the event isn't emitted and
            # nothing is committed, but any status the charm set stands. An _Abort before
            # the framework exists comes from the dispatcher, not the charm, so propagate
            # that as before.
            if e.exit_code != 0 or not hasattr(self, 'framework'):
                self._exit_tracing_mock()
                raise
            self._aborted_in_init = True
        except BaseException:
            # The runtime never calls destroy() if construction fails, so exit
            # the tracing patch here. Otherwise it stays suspended until the
            # garbage collector finalises it, and then restores stale globals
            # over the patch of a later run.
            self._exit_tracing_mock()
            raise

    def _exit_tracing_mock(self) -> None:
        if self._tracing_mock:
            self._tracing_mock.__exit__(None, None, None)
            self._tracing_mock = None

    def run(self):
        if self._aborted_in_init:
            return
        super().run()

    def _load_charm_meta(self):
        metadata = (self._charm_root / 'metadata.yaml').read_text()
        actions_meta = self._charm_root / 'actions.yaml'
        actions_metadata = actions_meta.read_text() if actions_meta.exists() else None
        config_meta = self._charm_root / 'config.yaml'
        config_metadata = config_meta.read_text() if config_meta.exists() else None

        return ops.CharmMeta.from_yaml(metadata, actions_metadata, config_metadata)

    @property
    def _framework_class(self):
        return functools.partial(CapturingFramework, context=self.context)

    def _setup_root_logging(self):
        # The warnings module captures this in _showwarning_orig, but we
        # shouldn't really be using a private method, so capture it ourselves as
        # well.
        original_showwarning = warnings.showwarning
        super()._setup_root_logging()
        # Ops also sets up logging to capture warnings, but we want the normal
        # output.
        logging.captureWarnings(False)
        warnings.showwarning = original_showwarning
        # Ops sets sys.excepthook to go to Juju's debug-log, but that's not
        # useful in a testing context, so we reset it here.
        sys.excepthook = sys.__excepthook__

    def _make_storage(self, _: _Dispatcher):
        # TODO: add use_juju_for_storage support
        storage = ops.storage.SQLiteStorage(':memory:')
        logger.info('Copying input state to storage.')
        self.store = UnitStateDB(storage)
        self.store.apply_state(self.state)
        return storage

    def _get_event_to_emit(self, event_name: str):
        if self.event._is_custom_event:
            assert self.event._custom_event is not None
            emitter_type = type(self.event._custom_event.emitter)
            # We require the event source to be an attribute on the charm object.
            # Essentially, we are replacing the unbound event with a bound one.
            event_kind = self.event._custom_event.event_kind
            # Real ops doesn't run properties on the charm and its objects at
            # this point, and a getter can have side effects that leak into the
            # output state (for example, logging or Pebble calls). Try the
            # attributes that need no getter first. Either level can be behind
            # a getter, so the fallback covers each combination. A computed
            # object is searched for both kinds of events in one pass, so that
            # its getter only runs once.
            stored, computed = _stored_attrs_of_type, _computed_attrs_of_type

            def any_(obj: object, attr_type: type[_T]) -> Iterator[_T]:
                yield from stored(obj, attr_type)
                yield from computed(obj, attr_type)

            for find_obj, find_events in (
                (stored, stored),
                (stored, computed),
                (computed, any_),
            ):
                for obj in find_obj(self.charm, ops.Object):
                    for events in find_events(obj, ops.ObjectEvents):
                        if type(events) is emitter_type:
                            return getattr(events, event_kind)

        owner = (
            self._get_owner(self.charm, self.event._owner_path) if self.event else self.charm.on
        )

        try:
            event_to_emit = getattr(owner, event_name)
        except AttributeError:
            ops_logger.debug('Event %s not defined for %s.', event_name, self.charm)
            raise NoObserverError(
                f'Cannot fire {event_name!r} on {owner}: invalid event (not on charm.on).',
            ) from None
        return event_to_emit

    def _object_to_ops_object(self, obj: Any) -> Any:
        if hasattr(obj, '_to_ops'):
            return obj._to_ops()
        if isinstance(obj, Secret):
            return self.charm.model.get_secret(id=obj.id, label=obj.label)
        if isinstance(obj, RelationBase):
            return self.charm.model.get_relation(obj.endpoint, obj.id)
        if isinstance(obj, Container):
            return self.charm.unit.get_container(obj.name)
        elif isinstance(obj, Storage):
            for storage in self.charm.model.storages[obj.name]:
                if storage.index == obj.index:
                    return storage
        return obj

    def _get_event_args(self, bound_event: ops.BoundEvent) -> tuple[list[Any], dict[str, Any]]:
        # For custom events, if the caller provided us with explicit args, we
        # merge them with the Juju ones (to handle libraries subclassing the
        # Juju events). We also handle converting from Scenario to ops types,
        # since the test code typically won't be able to create the ops objects,
        # as a model is required for many.
        args, kwargs = super()._get_event_args(bound_event)
        if self.event._custom_event_args is not None:
            for arg in self.event._custom_event_args:
                args.append(self._object_to_ops_object(arg))
        if self.event._custom_event_kwargs is not None:
            for key, value in self.event._custom_event_kwargs.items():
                kwargs[key] = self._object_to_ops_object(value)
        return args, kwargs

    @staticmethod
    def _get_owner(root: Any, path: Sequence[str]) -> ops.ObjectEvents:
        """Walk path on root to an ObjectEvents instance."""
        obj = root
        try:
            for step in path:
                obj = getattr(obj, step)
        except AttributeError:
            raise BadOwnerPath(
                f'event_owner_path {path!r} invalid: {step!r} leads to nowhere.',  # pyright: ignore[reportPossiblyUnboundVariable]
            ) from None
        if not isinstance(obj, ops.ObjectEvents):
            raise BadOwnerPath(
                f'event_owner_path {path!r} invalid: does not lead to an ObjectEvents instance.',
            )
        return obj

    def _close(self):
        """Now that we're done processing this event, read the charm state and expose it."""
        logger.info('Copying storage to output state.')
        assert self.store is not None
        deferred = self.store.get_deferred_events()
        stored_state = self.store.get_stored_states()
        self.state = dataclasses.replace(self.state, deferred=deferred, stored_states=stored_state)

    def destroy(self):
        # Must be run first, so that ops._main trace span is finished and can be read back.
        super().destroy()
        # _Manager.run() closes the framework in its finally block, but tests
        # often use `with runtime.exec(...) as mgr:` without calling
        # `mgr.run()`. Close defensively so the SQLite storage is released.
        # Only close if it hasn't already happened: Framework.close() itself
        # is idempotent, but charm libraries (for example tempo's
        # charm_tracing) replace the instance's close with a wrapper that is
        # not safe to invoke twice.
        if not self.framework._closed:
            self.framework.close()
        if self._tracing_mock:
            assert self._tracing_exporter
            self.trace_data = self._tracing_exporter.get_finished_spans()
            self._exit_tracing_mock()

        # Clean up logging handlers to avoid test pollution.
        logger = logging.getLogger()
        for handler in logger.handlers[:]:
            if isinstance(handler, JujuLogHandler):
                logger.removeHandler(handler)
        # Clear app ID cached when logging security events.
        _get_juju_log_and_app_id.cache_clear()


class CapturingFramework(ops.Framework):
    def __init__(self, *args: Any, context: Context[CharmType], **kwargs: Any):
        super().__init__(*args, **kwargs)
        self._context = context

    def set_breakpointhook(self) -> None:
        """No-op to avoid Ops interfering with breakpoint() in tests.

        Ops unconditionally overrides sys.breakpointhook to a handler that does nothing
        unless ``JUJU_DEBUG_AT`` is set -- but if ``JUJU_DEBUG_AT`` is set, then it will
        drop into a debugger when the event is emitted, which is not what we want in tests.
        By leaving it unchanged, we allow charm code to use breakpoint() as expected in tests.
        """
        pass

    def _emit(self, event: ops.EventBase):
        if self._context.capture_framework_events or not isinstance(
            event,
            (ops.PreCommitEvent, ops.CommitEvent, ops.CollectStatusEvent),
        ):
            # Dump/undump the event to ensure any custom attributes are (re)set by restore().
            event.restore(event.snapshot())
            self._context.emitted_events.append(event)

        return super()._emit(event)

    def _reemit(self, single_event_path: str | None = None):
        if not self._context.capture_deferred_events or single_event_path is not None:
            return super()._reemit(single_event_path)

        # Load all notices from storage as events.
        for event_path, _, _ in self._storage.notices(single_event_path):
            event_handle = ops.Handle.from_path(event_path)
            try:
                event = self.load_snapshot(event_handle)
            except ops.NoTypeError:
                continue
            event = cast('ops.EventBase', event)
            event.deferred = False
            self._forget(event)  # prevent tracking conflicts

            # Dump/undump the event to ensure any custom attributes are (re)set by restore().
            event.restore(event.snapshot())
            self._context.emitted_events.append(event)

        return super()._reemit(single_event_path)

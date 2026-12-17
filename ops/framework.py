# Copyright 2020 Canonical Ltd.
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

"""The ops library's infrastructure."""

from __future__ import annotations

import collections.abc
import inspect
import keyword
import logging
import marshal
import pathlib
import re
import sys
import types
import typing
import weakref
from collections.abc import Callable, Generator, Hashable, Iterable, Iterator
from collections.abc import Set as AbstractSet
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, NoReturn, Protocol, TypeAlias, TypeVar

import opentelemetry.trace

from . import charm
from ._private import tracer
from .model import Model, _ModelBackend
from .storage import JujuStorage, NoSnapshotError, SQLiteStorage

if TYPE_CHECKING:
    from typing_extensions import Self


class Serializable(typing.Protocol):
    """The type returned by :meth:`Framework.load_snapshot`."""

    handle_kind = ''

    @property
    def handle(self) -> Handle: ...  # ruff: ignore[undocumented-public-method]
    @handle.setter
    def handle(self, val: Handle): ...
    def snapshot(self) -> dict[str, Any]: ...  # ruff: ignore[undocumented-public-method]
    def restore(self, snapshot: dict[str, Any]) -> None: ...  # ruff: ignore[undocumented-public-method]


class _StoredObject(Protocol):
    _under: Any = None


StoredObject: TypeAlias = 'StoredList | StoredSet | StoredDict'

_Path: TypeAlias = str
_Kind: TypeAlias = str
_MethodName: TypeAlias = str
_EventKey: TypeAlias = str
# used to type Framework Attributes
_ObserverPath: TypeAlias = list[tuple[_Path, _MethodName, _Path, _EventKey]]
_ObjectPath: TypeAlias = tuple[_Path | None, _Kind]
_PathToObjectMapping: TypeAlias = dict[_Path, 'Object']
_PathToSerializableMapping: TypeAlias = dict[_Path, Serializable]

_T = TypeVar('_T')
_ObjectType = TypeVar('_ObjectType', bound='Object')

logger: logging.Logger = logging.getLogger(__name__)


class Handle:
    """Handle defines a name for an object in the form of a hierarchical path.

    The provided parent is the object (or that object's handle) that this handle
    sits under, or ``None`` if the object identified by this handle stands by itself
    as the root of its own hierarchy.

    The handle kind is a string that defines a namespace so objects with the
    same parent and kind will have unique keys.

    The handle key is a string uniquely identifying the object. No other objects
    under the same parent and kind may have the same key.
    """

    def __init__(self, parent: Handle | Object | None, kind: str, key: str | None):
        if isinstance(parent, Object):
            # if it's not an Object, it will be either a Handle (good) or None (no parent)
            parent = parent.handle
        self._parent: Handle | None = parent
        self._kind = kind
        self._key = key
        if parent:
            if key:
                self._path = f'{parent}/{kind}[{key}]'
            else:
                self._path = f'{parent}/{kind}'
        else:
            if key:
                self._path = f'{kind}[{key}]'
            else:
                self._path = f'{kind}'  # don't need f-string, but consistent with above

    def nest(self, kind: str, key: str | None) -> Handle:
        """Create a new handle as child of the current one."""
        return Handle(self, kind, key)

    def __hash__(self):
        return hash((self.parent, self.kind, self.key))

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Handle):
            return NotImplemented
        return (self.parent, self.kind, self.key) == (other.parent, other.kind, other.key)

    def __str__(self):
        return self.path

    @property
    def parent(self) -> Handle | None:
        """The handle of the handle's parent."""
        return self._parent

    @property
    def kind(self) -> str:
        """The handle's kind."""
        return self._kind

    @property
    def key(self) -> str | None:
        """The handle's key."""
        return self._key

    @property
    def path(self) -> str:
        """The handle's path."""
        return self._path

    @classmethod
    def from_path(cls, path: str) -> Handle:
        """Build a handle from the indicated path."""
        handle = None
        for pair in path.split('/'):
            pair = pair.split('[')
            good = False
            if len(pair) == 1:
                kind, key = pair[0], None
                good = True
            elif len(pair) == 2:
                kind, key = pair
                if key and key[-1] == ']':
                    key = key[:-1]
                    good = True
            if not good:
                raise RuntimeError(f'attempted to restore invalid handle path {path}')
            handle = Handle(handle, kind, key)  # type: ignore
        return typing.cast('Handle', handle)


class EventBase:
    """The base class for all events.

    Inherit this and override the ``snapshot`` and ``restore`` methods to
    create a custom event. Custom events should not inherit from any of the ops
    subclasses of ``EventBase``, such as ``RelationEvent``.
    """

    # gets patched in by `Framework.restore()`, if this event is being re-emitted
    # after being loaded from snapshot, or by `BoundEvent.emit()` if this
    # event is being fired for the first time.
    # TODO this is hard to debug, this should be refactored
    framework: Framework = None  # type: ignore
    """The :class:`Framework` instance (set by the framework itself)."""

    def __init__(self, handle: Handle):
        self.handle: Handle = handle
        self.deferred: bool = False

    def __repr__(self):
        return f'<{self.__class__.__name__} via {self.handle}>'

    def defer(self) -> None:
        """Defer the event to the future.

        Deferring an event from a handler puts that handler into a queue, to be
        called again the next time the charm is invoked. This invocation may be
        the result of an action, or any event other than metric events. The
        queue of events will be dispatched before the new event is processed.

        Important points that follow from the above:

        * ``defer()`` does not interrupt the execution of the current event
          handler. In almost all cases, a call to ``defer()`` should be followed
          by an explicit ``return`` from the handler;

        * the re-execution of the deferred event handler starts from the top of
          the handler method (not where defer was called);

        * only the handlers that actually called ``defer()`` are called again
          (that is: despite talking about “deferring an event” it is actually
          the handler/event combination that is deferred); and

        * any deferred events get processed before the event (or action) that
          caused the current invocation of the charm.

        The general desire to call ``defer()`` happens when some precondition
        isn't yet met. However, care should be exercised as to whether it is
        better to defer this event so that it is seen again, or whether it is
        better to just wait for the event that indicates the precondition has
        been met.

        For example, if handling a config change requires that two config
        values are changed, there's no reason to defer the first
        ``config-changed`` because there will be a *second* ``config-changed``
        event fired when the other config value changes.

        Similarly, if two events need to occur before execution can proceed
        (say event A and B), the event A handler could ``defer()`` because B
        has not been seen yet. However, that leads to:

        1. event A fires, calls defer()

        2. event B fires, event A handler is called first, still hasn't seen B
           happen, so is deferred again. Then B happens, which progresses since
           it has seen A.

        3. At some future time, event C happens, which also checks if A can
           proceed.
        """
        logger.debug('Deferring %s.', self)
        self.deferred = True

    def snapshot(self) -> dict[str, Any]:
        """Return the snapshot data that should be persisted.

        Subclasses must override to save any custom state.
        """
        return {}

    def restore(self, snapshot: dict[str, Any]) -> None:
        """Restore the value state from the given snapshot.

        Subclasses must override to restore their custom state.
        """
        self.deferred = False


class EventSource:
    """EventSource wraps an event type with a descriptor to facilitate observing and emitting.

    It is generally used as::

        class SomethingHappened(ops.EventBase):
            pass

        class SomeObject(Object):
            something_happened = ops.EventSource(SomethingHappened)

    With that, instances of that type will offer the ``someobj.something_happened``
    attribute which is a :class:`BoundEvent`, and may be used to emit and observe
    the event.
    """

    def __init__(self, event_type: type[EventBase]):
        if not isinstance(event_type, type) or not issubclass(event_type, EventBase):
            raise RuntimeError(
                f'Event requires a subclass of EventBase as an argument, got {event_type}'
            )
        self.event_type: type[EventBase] = event_type
        self.event_kind: str | None = None
        self.emitter_type: type[Object] | None = None

    def __set_name__(self, emitter_type: type[Object], event_kind: str):
        if self.event_kind is not None:
            raise RuntimeError(
                'EventSource({}) reused as {}.{} and {}.{}'.format(
                    self.event_type.__name__,
                    # emitter_type could still be None
                    getattr(self.emitter_type, '__name__', self.emitter_type),
                    self.event_kind,
                    emitter_type.__name__,
                    event_kind,
                )
            )
        self.event_kind = event_kind
        self.emitter_type = emitter_type

    def __get__(self, emitter: Object | None, emitter_type: type[Object]) -> BoundEvent:
        if emitter is None:
            return self  # type: ignore
        # Framework might not be available if accessed as CharmClass.on.event
        # rather than charm_instance.on.event, but in that case it couldn't be
        # emitted anyway, so there's no point to registering it.
        framework = getattr(emitter, 'framework', None)
        if framework is not None:
            framework.register_type(self.event_type, emitter, self.event_kind)
        return BoundEvent(emitter, self.event_type, typing.cast('str', self.event_kind))


class BoundEvent:
    """Event bound to an Object."""

    emitter: Object
    """The object that emits the event, for example ``charm.on``."""

    event_type: type[EventBase]
    """The class of the event, for example :class:`ops.StartEvent`."""

    event_kind: str
    """The name of the event on the emitter, for example ``'start'``."""

    def __init__(self, emitter: Object, event_type: type[EventBase], event_kind: str):
        self.emitter = emitter
        self.event_type = event_type
        self.event_kind = event_kind

    def __repr__(self):
        return (
            f'<BoundEvent {self.event_type.__name__} bound to '
            f'{type(self.emitter).__name__}.{self.event_kind} at {hex(id(self))}>'
        )

    def emit(self, *args: Any, **kwargs: Any) -> None:
        """Emit event to all registered observers.

        The current storage state is committed before and after each observer
        is notified.

        Note that the emission of custom events is handled immediately. In
        other words, custom events are not queued, but rather nested. For
        example::

            1. Main hook handler (emits custom_event_1)
            2.   Custom event 1 handler (emits custom_event_2)
            3.     Custom event 2 handler
            4.   Resume custom event 1 handler
            5. Resume main hook handler
        """
        framework = self.emitter.framework
        key = framework._next_event_key()
        event = self.event_type(Handle(self.emitter, self.event_kind, key), *args, **kwargs)
        event.framework = framework
        framework._emit(event)


class HandleKind:
    """Helper descriptor to define the Object.handle_kind field.

    The handle_kind for an object defaults to its type name, but it may
    be explicitly overridden if desired.
    """

    def __get__(self, obj: Object | None, obj_type: type[Object]) -> str:
        kind = typing.cast('str', obj_type.__dict__.get('handle_kind'))
        if kind:
            return kind
        return obj_type.__name__


class Object:
    """Initialize an Object as a new leaf in :class:`Framework`, identified by `key`.

    Args:
        parent: parent node in the tree.
        key: unique identifier for this object.

    Every object belongs to exactly one framework.

    Every object has a parent, which might be a framework.

    We track a "path to object," which is the path to the parent, plus the object's unique
    identifier. Event handlers use this identity to track the destination of their events, and the
    Framework uses this id to track persisted state between event executions.

    The Framework should raise an error if it ever detects that two objects with the same id have
    been created.

    """

    handle_kind: str = HandleKind()  # type: ignore

    def __init__(self, parent: Framework | Object, key: str | None):
        self.framework: Framework = None  # type: ignore
        self.handle: Handle = None  # type: ignore

        kind = self.handle_kind
        if isinstance(parent, Framework):
            self.framework = parent
            # Avoid Framework instances having a circular reference to themselves.
            if self.framework is self:
                self.framework = weakref.proxy(self.framework)
            self.handle = Handle(None, kind, typing.cast('str', key))
        else:
            self.framework = parent.framework
            self.handle = Handle(parent, kind, typing.cast('str', key))
        self.framework._track(self)  # type: ignore

        # TODO Detect conflicting handles here.

    @property
    def model(self) -> Model:
        """Shortcut for more simple access the model."""
        return self.framework.model


class ObjectEvents(Object):
    """Convenience type to allow defining ``.on`` attributes at class level."""

    handle_kind = 'on'

    def __init__(self, parent: Object | None = None, key: str | None = None):
        if parent is not None:
            super().__init__(parent, key)
        self._cache: weakref.WeakKeyDictionary[Object, Self] = weakref.WeakKeyDictionary()

    def __get__(self, emitter: Object | None, emitter_type: type[Object]) -> Self:
        if emitter is None:
            return self
        instance = self._cache.get(emitter)
        if instance is None:
            # Same type, different instance, more data. Doing this unusual construct
            # means people can subclass just this one class to have their own 'on'.
            instance = self._cache[emitter] = type(self)(emitter)
        return instance

    @classmethod
    def define_event(cls, event_kind: str, event_type: type[EventBase]) -> None:
        """Define an event on this type at runtime.

        Note that attempting to define the same event kind more than once will
        raise an "overlaps with existing type" runtime error. Ops uses a
        labeling system to track and reconstruct events between hook executions
        (each time a hook runs, the Juju Agent invokes a fresh instance of ops;
        there is no ops process that persists on the host between hooks).
        Having duplicate Python objects creates duplicate labels. Overwriting a
        previously created label means that only the latter code path will be
        run when the current event, if it does get deferred, is re-emitted. This
        is usually not what is desired, and is error-prone and ambiguous.

        Args:
            event_kind: An attribute name that will be used to access the
                        event. Must be a valid Python identifier, not be a keyword
                        or an existing attribute.
            event_type: A type of the event to define.

        Raises:
            RuntimeError: if the same event is defined twice, or if ``event_kind``
                is an invalid name.
        """
        prefix = 'unable to define an event with event_kind that '
        if not event_kind.isidentifier():
            raise RuntimeError(f'{prefix}is not a valid python identifier: {event_kind}')
        elif keyword.iskeyword(event_kind):
            raise RuntimeError(f'{prefix}is a python keyword: {event_kind}')
        try:
            getattr(cls, event_kind)
            raise RuntimeError(
                f'{prefix}overlaps with an existing type {cls} attribute: {event_kind}'
            )
        except AttributeError:
            pass

        event_descriptor = EventSource(event_type)
        event_descriptor.__set_name__(cls, event_kind)
        setattr(cls, event_kind, event_descriptor)

    def _event_kinds(self) -> list[str]:
        event_kinds: list[str] = []
        # We have to iterate over the class rather than instance to allow for properties which
        # might call this method (e.g., event views), leading to infinite recursion.
        for attr_name, attr_value in inspect.getmembers(type(self)):
            if isinstance(attr_value, EventSource):
                # We actually care about the bound_event, however, since it
                # provides the most info for users of this method.
                event_kinds.append(attr_name)
        return event_kinds

    def events(self) -> dict[str, BoundEvent]:
        """Return a mapping of event_kinds to bound_events for all available events."""
        return {event_kind: getattr(self, event_kind) for event_kind in self._event_kinds()}

    def __getitem__(self, key: str) -> PrefixedEvents:
        return PrefixedEvents(self, key)

    def __repr__(self):
        k = type(self)
        event_kinds = ', '.join(sorted(self._event_kinds()))
        return f'<{k.__module__}.{k.__qualname__}: {event_kinds}>'

    def __getattr__(self, name: str) -> Any:
        """The existence of this method tells type checkers to allow dynamic attributes.

        This allows charms to access dynamically-defined events such as
        ``self.on.db_relation_joined`` without Mypy/Pyright whining.
        """
        return super().__getattribute__(name)


class PrefixedEvents:
    """Events to be found in all events using a specific prefix."""

    def __init__(self, emitter: Object, key: str):
        self._emitter = emitter
        self._prefix = key.replace('-', '_') + '_'

    def __getattr__(self, name: str) -> BoundEvent:
        if '_prefix' not in self.__dict__:
            # Looking up attributes (as copy and pickle do) before __init__
            # has run must not recurse through self._emitter and self._prefix.
            raise AttributeError(name)
        return getattr(self._emitter, self._prefix + name)


class LifecycleEvent(EventBase):
    """Events tied to the lifecycle of the Framework object.

    Note: Here, "lifecycle" was poorly named and has nothing to do with the
    Juju [application] lifecycle.
    """

    def defer(self) -> NoReturn:
        """Lifecycle events are not deferrable like other events.

        This is because these events are run alongside each event invocation,
        so deferring would always end up simply doubling the work.

        Raises:
            RuntimeError: always.
        """
        raise RuntimeError('cannot defer lifecycle events')


class PreCommitEvent(LifecycleEvent):
    """Event that will be emitted first on commit."""


class CommitEvent(LifecycleEvent):
    """Event that will be emitted second on commit."""


class FrameworkEvents(ObjectEvents):
    """Manager of all framework events."""

    pre_commit = EventSource(PreCommitEvent)
    """Triggered before the :attr:`commit` event."""

    commit = EventSource(CommitEvent)
    """Triggered before event data is committed to storage."""


class NoTypeError(Exception):
    """No class to hold it was found when restoring an event."""

    handle_path: str
    """The handle path of the event that couldn't be restored."""

    def __init__(self, handle_path: str):
        self.handle_path = handle_path

    def __str__(self):
        return f'cannot restore {self.handle_path} since no class was registered for it'


# the message to show to the user when a pdb breakpoint goes active
_BREAKPOINT_WELCOME_MESSAGE = """
Starting pdb to debug charm operator.
Run `h` for help, `c` to continue, or `exit`/CTRL-d to abort.
Future breakpoints may interrupt execution again.
For more information, see:
https://documentation.ubuntu.com/juju/3.6/reference/juju-cli/list-of-juju-cli-commands/debug-code/

"""

_event_regex = r'^(|.*/)on/\w+\[\d+\]$'


class Framework(Object):
    """Main interface from the Charm to the ops library's infrastructure."""

    on = FrameworkEvents()
    """Used for :meth:`observe`-ing framework-specific events."""

    # Override properties from Object so that we can set them in __init__.
    model: Model = None  # type: ignore
    """The :class:`Model` instance for this charm."""

    meta: charm.CharmMeta = None  # type: ignore
    """The charm's metadata."""

    charm_dir: pathlib.Path = None  # type: ignore
    """The directory where the charm is running."""

    _stored: StoredStateData = None  # type: ignore

    def __init__(
        self,
        storage: SQLiteStorage | JujuStorage,
        charm_dir: str | pathlib.Path,
        meta: charm.CharmMeta,
        model: Model,
        event_name: str | None = None,
        juju_debug_at: set[str] | None = None,
        skip_duplicate_events: bool = True,
    ):
        super().__init__(self, None)

        # an old, deprecated __init__ interface accepted an Optional charm_dir,
        #  so we have to keep supporting it:
        if charm_dir is None:
            logger.warning('Framework should not be initialized with `charm_dir` set to None.')
            self.charm_dir = None  # type: ignore
        else:
            self.charm_dir = pathlib.Path(charm_dir)

        if event_name:
            event_name = event_name.replace('-', '_')
        self._event_name = event_name
        self.meta = meta
        self.model = model
        self.skip_duplicate_events: bool = skip_duplicate_events
        # [(observer_path, method_name, parent_path, event_key)]
        self._observers: _ObserverPath = []
        # {observer_path: observing Object}
        self._observer: _PathToObjectMapping = weakref.WeakValueDictionary()  # type: ignore
        # {object_path: object}
        self._objects: _PathToSerializableMapping = weakref.WeakValueDictionary()  # type: ignore
        # {(parent_path, kind): cls}
        # (parent_path, kind) is the address of _this_ object: the parent path
        # plus a 'kind' string that is the name of this object.
        self._type_registry: dict[_ObjectPath, type[Serializable]] = {}
        self._type_known: set[type[Serializable]] = set()

        if isinstance(storage, (str, pathlib.Path)):
            logger.warning('deprecated: Framework now takes a Storage not a path')
            storage = SQLiteStorage(storage)
        # TODO(benhoyt): should probably have a Storage protocol
        self._storage: SQLiteStorage = storage  # type: ignore

        # We can't use the higher-level StoredState because it relies on events.
        self.register_type(StoredStateData, None, StoredStateData.handle_kind)
        stored_handle = Handle(None, StoredStateData.handle_kind, '_stored')
        try:
            self._stored = typing.cast('StoredStateData', self.load_snapshot(stored_handle))
        except NoSnapshotError:
            self._stored = StoredStateData(self, '_stored')
            self._stored['event_count'] = 0

        # Flag to indicate that we already presented the welcome message in a debugger breakpoint
        self._breakpoint_welcomed: bool = False
        self._juju_debug_at = juju_debug_at or set()

        # Set to True once close() has run. Callers that close defensively
        # check this rather than calling close() again: charm libraries (for
        # example tempo's charm_tracing) replace the instance's close with a
        # wrapper that is not safe to invoke twice.
        self._closed: bool = False

    def set_breakpointhook(self) -> Any | None:
        """Hook into ``sys.breakpointhook`` so the builtin ``breakpoint()`` works as expected.

        This method is called by ``main``, and is not intended to be
        called by users of the framework itself outside of perhaps
        some testing scenarios.

        The ``breakpoint()`` function is a Python >= 3.7 feature.

        Returns:
            The old value of ``sys.breakpointhook``.
        """
        old_breakpointhook = getattr(sys, 'breakpointhook', None)
        if old_breakpointhook is not None:
            # Hook into builtin breakpoint, so if Python >= 3.7, devs will be able to just do
            # breakpoint()
            sys.breakpointhook = self.breakpoint
        return old_breakpointhook

    def close(self) -> None:
        """Close the underlying backends."""
        self._storage.close()
        self._closed = True

    def _track(self, obj: Serializable) -> None:
        """Track object and ensure it is the only object created using its handle path."""
        if obj is self:
            # Framework objects don't track themselves
            return
        if obj.handle.path in self.framework._objects:
            raise RuntimeError(f'two objects claiming to be {obj.handle.path} have been created')
        self._objects[obj.handle.path] = obj

    def _forget(self, obj: Serializable) -> None:
        """Stop tracking the given object. See also _track."""
        self._objects.pop(obj.handle.path, None)

    def commit(self) -> None:
        """Save changes to the underlying backends."""
        # Give a chance for objects to persist data they want to before a commit is made.
        self.on.pre_commit.emit()
        # Make sure snapshots are saved by instances of StoredStateData. Any possible state
        # modifications in on_commit handlers of instances of other classes will not be persisted.
        self.on.commit.emit()
        # Save our event count after all events have been emitted.
        self.save_snapshot(self._stored)
        self._storage.commit()

    def register_type(
        self,
        cls: type[Serializable],
        parent: Handle | Object | None,
        kind: str | None = None,
    ) -> None:
        """Register a type to a handle."""
        parent_path: str | None = None
        if isinstance(parent, Object):
            parent_path = parent.handle.path
        elif isinstance(parent, Handle):
            parent_path = parent.path

        kind_: str = kind or cls.handle_kind
        self._type_registry[parent_path, kind_] = cls
        self._type_known.add(cls)

    def _validate_snapshot_data(
        self, value: StoredStateData | EventBase, data: dict[str, Any]
    ) -> None:
        if type(value) not in self._type_known:
            raise RuntimeError(
                f'cannot save {type(value).__name__} values before registering that type'
            )

        # Use marshal as a validator, enforcing the use of simple types, as later the
        # information is really pickled, which is too error-prone for future evolution of the
        # stored data (e.g. if the developer stores a custom object and later changes its
        # class name; when unpickling the original class will not be there and event
        # data loading will fail).
        try:
            marshal.dumps(data)
        except ValueError:
            msg = 'unable to save the data for {}, it must contain only simple types: {!r}'
            raise ValueError(msg.format(value.__class__.__name__, data)) from None

    def save_snapshot(self, value: StoredStateData | EventBase) -> None:
        """Save a persistent snapshot of the provided value."""
        data = value.snapshot()
        self._validate_snapshot_data(value, data)
        self._storage.save_snapshot(value.handle.path, data)

    def load_snapshot(self, handle: Handle) -> Serializable:
        """Load a persistent snapshot."""
        parent_path = None
        if handle.parent:
            parent_path = handle.parent.path
        cls_or_none = self._type_registry.get((parent_path, handle.kind))
        if not cls_or_none:
            raise NoTypeError(handle.path)
        cls: type[Serializable] = cls_or_none
        data = self._storage.load_snapshot(handle.path)
        obj = cls.__new__(cls)
        obj.framework = self  # type: ignore
        obj.handle = handle
        obj.restore(data)
        self._track(obj)
        return obj

    def drop_snapshot(self, handle: Handle) -> None:
        """Discard a persistent snapshot."""
        self._storage.drop_snapshot(handle.path)

    def observe(self, bound_event: BoundEvent, observer: Callable[[Any], None]) -> None:
        """Register observer to be called when bound_event is emitted.

        If this is called multiple times for the same event type, the
        framework calls the observers in the order they were observed.

        The bound_event is generally provided as an attribute of the object that emits
        the event, and is created in this style::

            class SomeObject:
                something_happened = Event(SomethingHappened)

        That event may be observed as::

            framework.observe(someobj.something_happened, self._on_something_happened)

        Raises:
            TypeError: if bound_event or observer are the wrong type.
            ValueError: if a handle key in the path of the object that emits
                bound_event contains ``/`` or ``[``.
        """
        if not isinstance(bound_event, BoundEvent):
            raise TypeError(
                f'Framework.observe requires a BoundEvent as second parameter, got {bound_event}'
            )
        if not isinstance(observer, types.MethodType):
            raise TypeError(
                f"Framework.observe requires a method as the 'observer' parameter, got {observer}"
            )

        event_type = bound_event.event_type
        event_kind = bound_event.event_kind
        emitter = bound_event.emitter

        self.register_type(event_type, emitter, event_kind)

        if hasattr(emitter, 'handle'):
            emitter_path = emitter.handle.path
        else:
            raise TypeError(
                f'event emitter {type(emitter).__name__} must have a "handle" attribute'
            )
        # When the event is emitted, its path is parsed back into handles, which
        # fails if a key on the emitter's path contains a separator.
        try:
            restored_path = Handle.from_path(emitter_path).path
        except RuntimeError:
            restored_path = None
        if restored_path != emitter_path:
            raise ValueError(
                f'cannot observe events emitted by {emitter_path!r}: a handle key in '
                'that path contains "/" or "["'
            )

        method_name = observer.__name__

        assert isinstance(observer.__self__, Object), (
            "can't register observers that aren't `Object`s"
        )
        observer_obj = observer.__self__

        # Validate that the method has an acceptable call signature.
        sig = inspect.signature(observer, follow_wrapped=False)
        try:
            sig.bind(EventBase(None))  # type: ignore
        except TypeError as e:
            raise TypeError(
                f'{type(observer_obj).__name__}.{method_name} must be callable with '
                "only 'self' and the 'event'"
            ) from e

        # The observer is stored by name and looked up again when the event is
        # emitted, so a name that doesn't find the method is never called.
        if not hasattr(observer_obj, method_name):
            logger.warning(
                '%s has no attribute %r, so this observer will not be called. The usual '
                "causes are a decorator that doesn't use functools.wraps, and a "
                'name-mangled method (one whose name starts with two underscores).',
                type(observer_obj).__name__,
                method_name,
            )

        # TODO Prevent the exact same parameters from being registered more than once.

        self._observer[observer_obj.handle.path] = observer_obj
        self._observers.append((observer_obj.handle.path, method_name, emitter_path, event_kind))

    def _next_event_key(self) -> str:
        """Return the next event key that should be used, incrementing the internal counter."""
        # Increment the count first; this means the keys will start at 1, and 0
        # means no events have been emitted.
        self._stored['event_count'] += 1
        return str(self._stored['event_count'])

    def _event_is_in_storage(
        self, observer_path: str, method_name: str, event_path: str, event_data: dict[str, Any]
    ) -> bool:
        """Check if there is already a notice with the same snapshot in the storage."""
        # Check all the notices to see if there is one that is the same other
        # than the event ID.
        for (
            existing_event_path,
            existing_observer_path,
            existing_method_name,
        ) in self._storage.notices():
            if (
                existing_observer_path != observer_path
                or existing_method_name != method_name
                # The notices all have paths that include [id] at the end.
                or existing_event_path.rsplit('[', 1)[0] != event_path.rsplit('[', 1)[0]
            ):
                continue
            # Check if the snapshot for this notice is the same.
            try:
                existing_event_data = self._storage.load_snapshot(existing_event_path)
            except NoSnapshotError:
                existing_event_data = {}
            if event_data == existing_event_data:
                return True
        return False

    def _emit(self, event: EventBase) -> None:
        """See BoundEvent.emit for the public way to call this."""
        saved = False
        event_path = event.handle.path
        event_kind = event.handle.kind
        opentelemetry.trace.get_current_span().add_event(
            event.__class__.__qualname__,
            attributes={'deferred': event.deferred, 'kind': event_kind},
        )
        parent = event.handle.parent
        assert isinstance(parent, Handle), 'event handle must have a parent'
        parent_path = parent.path
        this_event_data = event.snapshot()
        self._validate_snapshot_data(event, this_event_data)
        # TODO Track observers by (parent_path, event_kind) rather than as a list of
        # all observers. Avoiding linear search through all observers for every event
        for observer_path, method_name, parent_path_, event_kind_ in self._observers:
            if parent_path_ != parent_path:
                continue
            if event_kind_ and event_kind_ != event_kind:
                continue
            if self.skip_duplicate_events and self._event_is_in_storage(
                observer_path, method_name, event_path, this_event_data
            ):
                logger.info(
                    'Skipping notice (%s/%s/%s) - already in the queue.',
                    event_path,
                    observer_path,
                    method_name,
                )
                # Note that there may be other (event+observer) pairs that are
                # not in the queue, and so may need to save the snapshot.
                continue
            if not saved:
                # Save the event for all known observers before the first notification
                # takes place, so that either everyone interested sees it, or nobody does.
                self._storage.save_snapshot(event.handle.path, this_event_data)
                saved = True
            # Again, only commit this after all notices are saved.
            self._storage.save_notice(event_path, observer_path, method_name)
        if saved:
            from . import tracing  # break circular import

            if tracing and not isinstance(event, LifecycleEvent):
                # To ensure that the trace data collected during the processing of early events
                # (such as install or start) are not evicted from the tracing buffer before the
                # tracing relation is established, we mark any dispatch where the Juju event has an
                # observer as "observed".
                # This increases the priority of those trace entries within the buffer, preserving
                # the initial trace data longer and helping charm developers analyze the charm's
                # behavior during application startup.
                # Framework events such as commit and collect-status are observed in nearly
                # every dispatch (StoredState observes commit), so they do not count.
                tracing._mark_observed()
            self._reemit(event_path)

    def reemit(self) -> None:
        """Reemit previously deferred events to the observers that deferred them.

        Only the specific observers that have previously deferred the event will be
        notified again. Observers that asked to be notified about events after it's
        been first emitted won't be notified, as that would mean potentially observing
        events out of order.
        """
        self._reemit()

    @contextmanager
    def _event_context(self, event_name: str, *, deferred: bool = False) -> Generator[None]:
        """Handles toggling the hook-is-running and event-is-deferred state in backends.

        This allows e.g. harness logic to know if it is executing within a running hook context
        or not.  It sets backend._hook_is_running equal to the name of the currently running
        hook (e.g. "set-leader") and reverts back to the empty string when the hook execution
        is completed. It also records whether the event is a deferred one being re-emitted,
        so that errors can report it.

        Usage:

            >>> import ops
            >>> from ops import testing
            >>> harness = testing.Harness(ops.CharmBase)
            >>> with harness._event_context('db-relation-changed'):
            ...     # Harness thinks it is running an event hook.
            ...     pass
            >>> with harness._event_context(''):
            ...     # Harness thinks it is not running an event hook.
            ...     pass
            >>> harness.cleanup()
        """
        backend: _ModelBackend | None = self.model._backend if self.model else None
        if not backend:
            yield  # context does nothing in this case
            return

        old_event_name = self._event_name
        self._event_name = event_name

        old_hook_is_running = backend._hook_is_running
        old_event_is_deferred = backend._event_is_deferred
        backend._hook_is_running = event_name
        backend._event_is_deferred = deferred
        try:
            yield
        finally:
            backend._hook_is_running = old_hook_is_running
            backend._event_is_deferred = old_event_is_deferred
            self._event_name = old_event_name

    def _reemit(self, single_event_path: str | None = None) -> None:
        last_event_path = None
        deferred = True
        notices = tuple(self._storage.notices(single_event_path))
        # An event has a notice per observer that deferred it; warn once per event.
        warned_unknown: set[str] = set()
        for i, (event_path, observer_path, method_name) in enumerate(notices):
            event_handle = Handle.from_path(event_path)

            if last_event_path != event_path:
                if not deferred and last_event_path is not None:
                    self._storage.drop_snapshot(last_event_path)
                last_event_path = event_path
                deferred = False

            try:
                event = self.load_snapshot(event_handle)
            except NoTypeError:
                if event_path not in warned_unknown:
                    warned_unknown.add(event_path)
                    logger.warning(
                        'Dropping the deferred event %s: its type is no longer registered. '
                        'For deferred events to be re-emitted, create the object that '
                        'defines the event on every dispatch.',
                        event_path,
                    )
                self._storage.drop_notice(event_path, observer_path, method_name)
                continue

            event = typing.cast('EventBase', event)
            event.deferred = False
            observer = self._observer.get(observer_path)

            if observer:
                if single_event_path is None:
                    logger.debug(
                        'Re-emitting deferred event %s (%d of %d in queue).',
                        event,
                        i + 1,
                        len(notices),
                    )
                elif isinstance(event, LifecycleEvent):
                    # Ignore Lifecycle events: they are "private" and not interesting.
                    pass
                elif self._event_name and self._event_name != event.handle.kind:
                    # if the event we are emitting now is not the event being
                    # dispatched, and it also is not an event we have deferred,
                    # and is also not a lifecycle (framework-emitted) event,
                    # it must be a custom event
                    logger.debug('Emitting custom event %s.', event)

                custom_handler = getattr(observer, method_name, None)
                if custom_handler is None:
                    logger.warning(
                        'Observer %s has no method %r to handle the event %s.',
                        observer_path,
                        method_name,
                        event,
                    )
                else:
                    event_is_from_juju = isinstance(event, charm.HookEvent)
                    event_is_action = isinstance(event, charm.ActionEvent)
                    if event_is_from_juju:
                        event_type = 'hook'
                    elif event_is_action:
                        event_type = 'action'
                    elif isinstance(event, LifecycleEvent):
                        event_type = 'framework'
                    else:
                        event_type = 'custom'
                    obs_class = observer.__class__.__qualname__
                    with tracer.start_as_current_span(f'{event_handle.kind}: {obs_class}') as span:
                        span.set_attribute('deferred', single_event_path is None)
                        span.set_attribute('event', repr(event))
                        span.set_attribute('event_type', event_type)
                        span.set_attribute('event_class', event.__class__.__qualname__)
                        span.set_attribute('event_name', event_handle.kind)
                        span.set_attribute('handler', f'{observer_path}.{method_name}')
                        with self._event_context(
                            event_handle.kind, deferred=single_event_path is None
                        ):
                            if (
                                event_is_from_juju or event_is_action
                            ) and self._juju_debug_at.intersection({'all', 'hook'}):
                                # Present the welcome message and run under PDB.
                                import pdb  # Import expensive module only when needed.

                                self._show_debug_code_message()
                                pdb.runcall(custom_handler, event)
                            else:
                                # Regular call to the registered method.
                                custom_handler(event)

            else:
                logger.warning(
                    'Reference to ops.Object at path %s has been garbage collected '
                    'between when the charm was initialised and when the event was emitted. '
                    'Make sure sure you store a reference to the observer.',
                    observer_path,
                )

            if event.deferred:
                deferred = True
            else:
                self._storage.drop_notice(event_path, observer_path, method_name)
            # We intentionally consider this event to be dead and reload it from
            # scratch in the next path.
            self.framework._forget(event)

        if not deferred and last_event_path is not None:
            self._storage.drop_snapshot(last_event_path)

    def _show_debug_code_message(self) -> None:
        """Present the welcome message (only once!) when using debugger functionality."""
        if not self._breakpoint_welcomed:
            self._breakpoint_welcomed = True
            print(_BREAKPOINT_WELCOME_MESSAGE, file=sys.stderr, end='')

    def breakpoint(self, name: str | None = None) -> None:
        """Add breakpoint, optionally named, at the place where this method is called.

        For the breakpoint to be activated the JUJU_DEBUG_AT environment variable
        must be set to "all" or to the specific name parameter provided, if any. In every
        other situation calling this method does nothing.

        The framework also provides a standard breakpoint named "hook", that will
        stop execution when a hook event is about to be handled.

        For those reasons, the "all" and "hook" breakpoint names are reserved.

        Raises:
            ValueError: if the breakpoint name is invalid.
        """
        # If given, validate the name comply with all the rules
        if name is not None:
            if not isinstance(name, str):
                raise TypeError('breakpoint names must be strings')
            if name in ('hook', 'all'):
                raise ValueError('breakpoint names "all" and "hook" are reserved')
            if not re.match(r'^[a-z0-9]([a-z0-9\-]*[a-z0-9])?$', name):
                raise ValueError('breakpoint names must look like "foo" or "foo-bar"')

        indicated_breakpoints = self._juju_debug_at
        if not indicated_breakpoints:
            return

        if 'all' in indicated_breakpoints or name in indicated_breakpoints:
            import pdb  # Import expensive module only when needed.

            self._show_debug_code_message()

            # If we call set_trace() directly it will open the debugger *here*, so indicating
            # it to use our caller's frame
            code_frame = inspect.currentframe().f_back  # type: ignore
            pdb.Pdb().set_trace(code_frame)
        else:
            logger.warning(
                'Breakpoint %r skipped (not found in the requested breakpoints: %s)',
                name,
                indicated_breakpoints,
            )

    def remove_unreferenced_events(self) -> None:
        """Remove events from storage that are not referenced.

        In older versions of the framework, events that had no observers would get recorded but
        never deleted. This makes a best effort to find these events and remove them from the
        database.
        """
        event_regex = re.compile(_event_regex)
        to_remove: list[str] = []
        for handle_path in self._storage.list_snapshots():
            if event_regex.match(handle_path):
                notices = self._storage.notices(handle_path)
                if next(notices, None) is None:
                    # There are no notices for this handle_path, it is valid to remove it
                    to_remove.append(handle_path)
        for handle_path in to_remove:
            self._storage.drop_snapshot(handle_path)


class StoredStateData(Object):
    """Manager of the stored data."""

    def __init__(self, parent: Object, attr_name: str):
        super().__init__(parent, attr_name)
        self._cache: dict[str, Any] = {}
        self.dirty: bool = False

    def __getitem__(self, key: str) -> Any:
        return self._cache.get(key)

    def __setitem__(self, key: str, value: Any):
        self._cache[key] = value
        self.dirty = True

    def __contains__(self, key: str):
        return key in self._cache

    def snapshot(self) -> dict[str, Any]:
        """Return the current state."""
        return self._cache

    def restore(self, snapshot: dict[str, Any]) -> None:
        """Restore current state to the given snapshot."""
        self._cache = snapshot
        self.dirty = False

    def on_commit(self, event: EventBase) -> None:
        """Save changes to the storage backend."""
        if self.dirty:
            self.framework.save_snapshot(self)
            self.dirty = False


class BoundStoredState:
    """Stored state data bound to a specific Object."""

    if TYPE_CHECKING:
        # to help the type checker and IDEs:
        @property
        def _data(self) -> StoredStateData: ...

        @property
        def _attr_name(self) -> str: ...

    def __init__(self, parent: Object, attr_name: str):
        parent.framework.register_type(StoredStateData, parent)

        handle = Handle(parent, StoredStateData.handle_kind, attr_name)
        try:
            data = parent.framework.load_snapshot(handle)
        except NoSnapshotError:
            data = StoredStateData(parent, attr_name)

        # __dict__ is used to avoid infinite recursion.
        self.__dict__['_data'] = data
        self.__dict__['_attr_name'] = attr_name

        parent.framework.observe(parent.framework.on.commit, self._data.on_commit)

    def __getattr__(self, key: str) -> Any:
        if '_data' not in self.__dict__:
            # Looking up attributes (as copy and pickle do) before __init__
            # has run must not recurse through self._data.
            raise AttributeError(key)
        # "on" is the only reserved key that can't be used in the data map.
        if key == 'on':
            raise AttributeError("attribute 'on' is reserved")
        if key not in self._data:
            raise AttributeError(f"attribute '{key}' is not stored")
        return _wrap_stored(self._data, self._data[key])

    def __setattr__(self, key: str, value: Any) -> None:
        if key == 'on':
            raise AttributeError("attribute 'on' is reserved and cannot be set")

        unwrapped = _unwrap_stored(self._data, value)

        if not isinstance(unwrapped, (type(None), int, float, str, bytes, list, dict, set)):
            raise AttributeError(
                f'attribute {key!r} cannot be a {type(unwrapped).__name__}: '
                'must be int/float/dict/list/etc'
            )

        self._data[key] = unwrapped

    def set_default(self, **kwargs: Any) -> None:
        """Set the value of any given key if it has not already been set.

        Keys that are already set are left unchanged and their new values are
        not checked. Other values are checked in the same way as when the
        stored state is saved, so a value must contain only simple types, such
        as None, numbers, strings, bytes, and lists, tuples, sets and dicts of
        these. Unlike attribute assignment, this accepts tuples and frozensets.

        Raises:
            AttributeError: if a key that is not already set is ``on``, which is
                reserved, or if its value contains something other than simple
                types, so it cannot be stored.
        """
        for k, v in kwargs.items():
            if k not in self._data:
                if k == 'on':
                    raise AttributeError("attribute 'on' is reserved and cannot be set")
                unwrapped = _unwrap_stored(self._data, v)
                _check_storable(k, unwrapped)
                self._data[k] = unwrapped


class StoredState:
    """A class used to store data the charm needs, persisted across invocations.

    Instances of ``MyClass`` can transparently save state between invocations by
    setting attributes on ``_stored``. Initial state should be set with
    ``set_default`` on the bound object; for example::

        class MyClass(ops.Object):
            _stored = ops.StoredState()

            def __init__(self, parent, key):
                super().__init__(parent, key)
                self._stored.set_default(seen=set())
                self.framework.observe(self.on.seen, self._on_seen)

            def _on_seen(self, event):
                self._stored.seen.add(event.uuid)

    Data is stored alongside the charm (in the charm container for Kubernetes
    sidecar charms, and on the machine for machine charms). The exception is the
    deprecated case of charms explicitly passing ``True`` for
    ``use_juju_for_storage`` when running :meth:`ops.main`.

    For machine charms, charms are upgraded in-place on the machine, so the data
    is preserved. For Kubernetes sidecar charms, when the charm is upgraded, the
    pod is replaced, so any data is lost. When data should be preserved across
    upgrades, Kubernetes sidecar charms should use a peer-relation for the data
    instead of `StoredState`.
    """

    def __init__(self):
        self.parent_type: type[Any] | None = None
        self.attr_name: str | None = None

    @typing.overload
    def __get__(self, parent: None, parent_type: type[_ObjectType]) -> StoredState: ...
    @typing.overload
    def __get__(self, parent: _ObjectType, parent_type: type[_ObjectType]) -> BoundStoredState: ...
    def __get__(
        self, parent: _ObjectType | None, parent_type: type[_ObjectType]
    ) -> StoredState | BoundStoredState:
        if self.parent_type is not None and self.parent_type not in parent_type.mro():
            # the StoredState instance is being shared between two unrelated classes
            # -> unclear what is expected of us -> bail out
            raise RuntimeError(
                f'StoredState shared by {self.parent_type.__name__} and {parent_type.__name__}'
            )

        if parent is None:
            # accessing via the class directly (e.g. MyClass.stored)
            return self

        bound = None
        if self.attr_name is not None:
            bound = parent.__dict__.get(self.attr_name)
            if bound is not None:
                # we already have the thing from a previous pass, huzzah
                return bound

        # need to find ourselves amongst the parent's bases
        for cls in parent_type.mro():
            for attr_name, attr_value in cls.__dict__.items():
                if attr_value is not self:
                    continue
                # we've found ourselves! is it the first time?
                if bound is not None:
                    # the StoredState instance is being stored in two different
                    # attributes -> unclear what is expected of us -> bail out
                    raise RuntimeError(
                        f'StoredState shared by {cls.__name__}.{self.attr_name} and '
                        f'{cls.__name__}.{attr_name}'
                    )
                # we've found ourselves for the first time; save where, and bind the object
                self.attr_name = attr_name
                self.parent_type = cls
                bound = BoundStoredState(parent, attr_name)

        if bound is not None:
            # cache the bound object to avoid the expensive lookup the next time
            # (don't use setattr, to keep things symmetric with the fast-path lookup above)

            # attr_name is optional at descriptor level, but we're bound now: it's
            # guaranteed to be a string. We need to help the type checker:
            assert isinstance(self.attr_name, str)
            parent.__dict__[self.attr_name] = bound
            return bound

        raise AttributeError(
            f'cannot find {self.__class__.__name__} attribute in type {parent_type.__name__}'
        )


def _wrap_stored(parent_data: StoredStateData, value: Any) -> Any:
    if isinstance(value, dict):
        return StoredDict(parent_data, value)  # type: ignore
    if isinstance(value, list):
        return StoredList(parent_data, value)  # type: ignore
    if isinstance(value, set):
        return StoredSet(parent_data, value)  # type: ignore
    return value


def _unwrap_stored(parent_data: StoredStateData, value: Any) -> Any:
    if isinstance(value, (StoredDict, StoredList, StoredSet)):
        return value._under
    return value


def _check_storable(key: str, value: Any) -> None:
    # Use the same check that Framework.save_snapshot makes on commit, so the
    # error is raised where the value is set rather than in a later commit.
    try:
        marshal.dumps(value)
    except ValueError as e:
        raise AttributeError(
            f'attribute {key!r} cannot be stored, it must contain only simple types: {value!r}'
        ) from e


def _wrapped_repr(obj: _StoredObject) -> str:
    t = type(obj)
    if obj._under:
        return f'{t.__module__}.{t.__name__}({obj._under!r})'
    else:
        return f'{t.__module__}.{t.__name__}()'


class StoredDict(typing.MutableMapping[Hashable, Any]):
    """A dict-like object that uses the StoredState as backend.

    Charms are not expected to use this class directly. Adding a
    :class:`StoredState` attribute to a charm class will automatically use this
    class to store dictionaries.
    """

    def __init__(self, stored_data: StoredStateData, under: dict[Hashable, Any]):
        self._stored_data = stored_data
        self._under = under

    def __getitem__(self, key: Hashable) -> Any:
        return _wrap_stored(self._stored_data, self._under[key])

    def __setitem__(self, key: Hashable, value: Any):
        self._under[key] = _unwrap_stored(self._stored_data, value)
        self._stored_data.dirty = True

    def __delitem__(self, key: Hashable):
        del self._under[key]
        self._stored_data.dirty = True

    def __iter__(self) -> Iterator[Hashable]:
        return self._under.__iter__()

    def __len__(self):
        return len(self._under)

    def __eq__(self, other: object) -> bool:
        if isinstance(other, StoredDict):
            return self._under == other._under
        elif isinstance(other, collections.abc.Mapping):
            return self._under == other
        else:
            return NotImplemented

    def __repr__(self):
        return _wrapped_repr(self)


class StoredList(typing.MutableSequence[Any]):
    """A list-like object that uses the StoredState as backend.

    Charms are not expected to use this class directly. Adding a
    :class:`StoredState` attribute to a charm class will automatically use this
    class to store lists.
    """

    def __init__(self, stored_data: StoredStateData, under: list[Any]):
        self._stored_data = stored_data
        self._under = under

    def __getitem__(self, index: int) -> Any:
        return _wrap_stored(self._stored_data, self._under[index])

    def __setitem__(self, index: int | slice, value: Any):
        if isinstance(index, slice):
            self._under[index] = [_unwrap_stored(self._stored_data, v) for v in value]
        else:
            self._under[index] = _unwrap_stored(self._stored_data, value)
        self._stored_data.dirty = True

    def __delitem__(self, index: int):
        del self._under[index]
        self._stored_data.dirty = True

    def __len__(self):
        return len(self._under)

    def insert(self, index: int, value: Any) -> None:
        """Insert value before index."""
        self._under.insert(index, _unwrap_stored(self._stored_data, value))
        self._stored_data.dirty = True

    def append(self, value: Any) -> None:
        """Append value to the end of the list."""
        self._under.append(_unwrap_stored(self._stored_data, value))
        self._stored_data.dirty = True

    def __eq__(self, other: object) -> bool:
        if isinstance(other, StoredList):
            return self._under == other._under
        elif isinstance(other, list):
            return self._under == other
        else:
            return NotImplemented

    def __lt__(self, other: StoredList | list[Any]) -> bool:
        if isinstance(other, StoredList):
            return self._under < other._under
        elif isinstance(other, list):
            return self._under < other
        else:
            return NotImplemented

    def __le__(self, other: StoredList | list[Any]) -> bool:
        if isinstance(other, StoredList):
            return self._under <= other._under
        elif isinstance(other, list):
            return self._under <= other
        else:
            return NotImplemented

    def __gt__(self, other: StoredList | list[Any]) -> bool:
        if isinstance(other, StoredList):
            return self._under > other._under
        elif isinstance(other, list):
            return self._under > other
        else:
            return NotImplemented

    def __ge__(self, other: StoredList | list[Any]) -> bool:
        if isinstance(other, StoredList):
            return self._under >= other._under
        elif isinstance(other, list):
            return self._under >= other
        else:
            return NotImplemented

    def __repr__(self):
        return _wrapped_repr(self)


class StoredSet(typing.MutableSet[Any]):
    """A set-like object that uses the StoredState as backend.

    Charms are not expected to use this class directly. Adding a
    :class:`StoredState` attribute to a charm class will automatically use this
    class to store sets.
    """

    def __init__(self, stored_data: StoredStateData, under: set[Any]):
        self._stored_data = stored_data
        self._under = under

    def add(self, key: Any) -> None:
        """Add a key to a set.

        This has no effect if the key is already present.
        """
        self._under.add(key)
        self._stored_data.dirty = True

    def discard(self, key: Any) -> None:
        """Remove a key from a set if it is a member.

        If the key is not a member, do nothing.
        """
        self._under.discard(key)
        self._stored_data.dirty = True

    def __contains__(self, key: Any):
        return key in self._under

    def __iter__(self) -> Iterator[Any]:
        return self._under.__iter__()

    def __len__(self):
        return len(self._under)

    @classmethod
    def _from_iterable(cls, it: Iterable[_T]) -> set[_T]:
        """Construct an instance of the class from any iterable input.

        Per https://docs.python.org/3/library/collections.abc.html
        if the Set mixin is being used in a class with a different constructor signature,
        override _from_iterable() with a classmethod that can construct new instances
        from an iterable argument.
        """
        return set(it)

    def __le__(self, other: StoredSet | AbstractSet[Any]) -> bool:
        if isinstance(other, StoredSet):
            return self._under <= other._under
        elif isinstance(other, collections.abc.Set):
            return self._under <= other
        else:
            return NotImplemented

    def __ge__(self, other: StoredSet | AbstractSet[Any]) -> bool:
        if isinstance(other, StoredSet):
            return self._under >= other._under
        elif isinstance(other, collections.abc.Set):
            return self._under >= other
        else:
            return NotImplemented

    def __eq__(self, other: object) -> bool:
        if isinstance(other, StoredSet):
            return self._under == other._under
        elif isinstance(other, collections.abc.Set):
            return self._under == other
        else:
            return NotImplemented

    def __repr__(self):
        return _wrapped_repr(self)

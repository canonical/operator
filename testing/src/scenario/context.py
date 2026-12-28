# Copyright 2023 Canonical Ltd.
# See LICENSE file for licensing details.

"""Test Context.

The test `Context` object provides the context of the wider Juju system that the
specific `State` exists in, and the events that can be executed on that `State`.
"""

from __future__ import annotations

import copy
import functools
import pathlib
import shutil
import sys
import tempfile
import weakref
from collections.abc import Callable, Mapping
from contextlib import contextmanager
from types import TracebackType
from typing import TYPE_CHECKING, Any, Generic

from typing_extensions import deprecated

import ops
from ops._private.harness import ActionFailed

from . import _charmcraft_extensions
from ._runtime import Runtime
from .errors import (
    AlreadyEmittedError,
    ContextSetupError,
    MetadataNotFoundError,
)
from .logger import logger as scenario_logger
from .state import (
    CharmType,
    CheckInfo,
    Container,
    Event,
    Notice,
    Secret,
    Storage,
    _Action,
    _apply_extensions,
    _CharmSpec,
)
from .state import (
    _Event as _Event,  # Some charms' tests import this from here.
)

if TYPE_CHECKING:  # pragma: no cover
    from opentelemetry.sdk.trace import ReadableSpan

    from ops._private.harness import ExecArgs

    from ._ops_main_mock import Ops
    from .state import (
        AnyJson,
        JujuLogLine,
        RelationBase,
        State,
        _EntityStatus,
    )

logger = scenario_logger.getChild('runtime')

_DEFAULT_JUJU_VERSION = '3.6.14'


def _check_extensions_allow(
    extensions: list[str],
    *,
    actions: dict[str, Any] | None,
    config: dict[str, Any] | None,
) -> None:
    """Raise ValueError if an extension provides config or actions that are also given separately.

    This matches ``charmcraft pack``, which rejects a ``config.yaml`` or
    ``actions.yaml`` file when an extension has already provided that section.
    """
    for ext_name in extensions:
        if config is not None and _charmcraft_extensions.CONFIG.get(ext_name):
            raise ValueError(
                f'Cannot specify config separately when the {ext_name!r} extension '
                "provides config; put the options in the charm metadata's 'config' section, "
                'leaving out any the extension already provides'
            )
        if actions is not None and _charmcraft_extensions.ACTIONS.get(ext_name):
            raise ValueError(
                f'Cannot specify actions separately when the {ext_name!r} extension '
                "provides actions; put them in the charm metadata's 'actions' section, "
                'leaving out any the extension already provides'
            )


def _check_event(event: Event) -> None:
    """Raise TypeError if ``event`` is an event name or an uncalled ``ctx.on`` method."""
    # Help people transition from Scenario 6, where events were passed by
    # name. This doesn't need to track new CharmEvents methods: any name not
    # listed here gets the generic suggestion.
    if isinstance(event, str):
        name = event.replace('-', '_')
        if name in (
            'install',
            'start',
            'stop',
            'remove',
            'update_status',
            'config_changed',
            'upgrade_charm',
            'pre_series_upgrade',
            'post_series_upgrade',
            'leader_elected',
            'collect_app_status',
            'collect_unit_status',
        ):
            suggested = f'{name}()'
        elif name in ('secret_changed', 'secret_rotate'):
            suggested = f'{name}(my_secret)'
        elif name in ('secret_expired', 'secret_remove'):
            suggested = f'{name}(my_secret, revision=1)'
        elif name in (
            'relation_created',
            'relation_joined',
            'relation_changed',
            'relation_departed',
            'relation_broken',
        ):
            suggested = f'{name}(my_relation)'
        elif name in ('storage_attached', 'storage_detaching'):
            suggested = f'{name}(my_storage)'
        elif name == 'pebble_ready':
            suggested = f'{name}(my_container)'
        elif name == 'pebble_custom_notice':
            suggested = f'{name}(my_container, my_notice)'
        else:
            suggested = 'event()'
        raise TypeError(
            f'call with an event from `ctx.on`, like `ctx.on.{suggested}`',
        )
    if callable(event):
        raise TypeError(
            'You should call the event method. Did you forget to add parentheses?',
        )


class Manager(Generic[CharmType]):
    """Context manager to offer test code some runtime charm object introspection.

    This class should not be instantiated directly: use a :class:`Context`
    in a ``with`` statement instead, for example::

        ctx = Context(MyCharm)
        with ctx(ctx.on.start(), State()) as mgr:
            mgr.charm.setup()
            mgr.run()
    """

    def __init__(
        self,
        ctx: Context[CharmType],
        arg: Event,
        state_in: State,
    ):
        _check_event(arg)
        self._ctx = ctx
        self._arg = arg
        self._state_in = state_in

        self._emitted: bool = False
        self._wrapped_ctx_exited: bool = False

        self.ops: Ops[CharmType] | None = None

    @property
    def charm(self) -> CharmType:
        """The charm object instantiated by ops to handle the event.

        The charm is only available during the context manager scope.
        """
        if self.ops is None:
            raise RuntimeError(
                'you should __enter__ this context manager before accessing this',
            )
        if self.ops._aborted_in_init:
            raise RuntimeError(
                "the charm's __init__ exited early (for example, load_config(errors='blocked') "
                'found invalid config), so there is no charm object',
            )
        return self.ops.charm

    @property
    def _runner(self):
        return self._ctx._run

    def __enter__(self):
        self._wrapped_ctx = wrapped_ctx = self._runner(self._arg, self._state_in)
        self.ops = wrapped_ctx.__enter__()
        return self

    def run(self) -> State:
        """Emit the event and proceed with charm execution.

        This can only be done once.
        """
        if self._emitted:
            raise AlreadyEmittedError('Can only run once.')
        if not self.ops:
            raise RuntimeError(
                'you should __enter__ this context manager before running it',
            )
        self._emitted = True
        try:
            self.ops.run()
        except BaseException:
            # Hand the exception to Runtime.exec()'s __exit__ to tear down the env.
            # That __exit__ suppresses a clean early exit (_Abort(0)), which we shouldn't raise.
            suppressed = self._exit_wrapped_ctx(*sys.exc_info())
            if not suppressed:
                raise
        # On success we must pass (None, None, None) explicitly — not
        # sys.exc_info(). When run() is invoked from Manager.__exit__ (the
        # implicit-run path), sys.exc_info() reports the *outer* exception
        # that triggered __exit__, and leaking that into Runtime.exec()'s
        # happy-path teardown would mask the real result (e.g. ActionFailed
        # raised on normal exit when the charm called evt.fail()).
        self._exit_wrapped_ctx(None, None, None)

        assert self._ctx._output_state is not None
        return self._ctx._output_state

    def _exit_wrapped_ctx(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> bool:
        """Close the Runtime.exec() context exactly once.

        Returns:
            Whether the context suppressed the exception.
        """
        if self._wrapped_ctx_exited:
            return False
        self._wrapped_ctx_exited = True
        return bool(self._wrapped_ctx.__exit__(exc_type, exc_val, exc_tb))

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any):
        try:
            if not self._emitted:
                logger.debug(
                    "user didn't emit the event within the context manager scope. "
                    'Doing so implicitly upon exit...',
                )
                self.run()
        finally:
            # Always tear down Runtime.exec(), even if run() raised. Leaving it
            # open leaks the env snapshot (including OPERATOR_DISPATCH) into
            # subsequent tests in the same process.
            self._exit_wrapped_ctx(exc_type, exc_val, exc_tb)


def _copy_doc(original_func: Callable[..., Any]):
    """Copy the docstring from `original_func` to the wrapped function."""

    def decorator(wrapper_func: Callable[..., Any]):
        @functools.wraps(wrapper_func)
        def wrapped(*args: Any, **kwargs: Any):
            return wrapper_func(*args, **kwargs)

        wrapped.__doc__ = original_func.__doc__
        return wrapped

    return decorator


class CharmEvents:
    """Events generated by Juju or ops pertaining to the application lifecycle.

    The events listed as attributes of this class should be accessed via the
    :attr:`Context.on` attribute. For example::

        ctx.run(ctx.on.config_changed(), state)

    This behaves similarly to the :class:`ops.CharmEvents` class but is much
    simpler as there are no dynamically named attributes, and no ``__getattr__``
    version to get events. In addition, all of the attributes are methods,
    which are used to connect the event to the specific object that they relate
    to (or, for simpler events like "start" or "stop", take no arguments).
    """

    @staticmethod
    @_copy_doc(ops.InstallEvent)
    def install() -> Event:  # ruff: ignore[undocumented-public-method]
        return Event('install')

    @staticmethod
    @_copy_doc(ops.StartEvent)
    def start() -> Event:  # ruff: ignore[undocumented-public-method]
        return Event('start')

    @staticmethod
    @_copy_doc(ops.StopEvent)
    def stop() -> Event:  # ruff: ignore[undocumented-public-method]
        return Event('stop')

    @staticmethod
    @_copy_doc(ops.RemoveEvent)
    def remove() -> Event:  # ruff: ignore[undocumented-public-method]
        return Event('remove')

    @staticmethod
    @_copy_doc(ops.UpdateStatusEvent)
    def update_status() -> Event:  # ruff: ignore[undocumented-public-method]
        return Event('update_status')

    @staticmethod
    @_copy_doc(ops.ConfigChangedEvent)
    def config_changed() -> Event:  # ruff: ignore[undocumented-public-method]
        return Event('config_changed')

    @staticmethod
    @_copy_doc(ops.UpgradeCharmEvent)
    def upgrade_charm() -> Event:  # ruff: ignore[undocumented-public-method]
        return Event('upgrade_charm')

    @staticmethod
    @_copy_doc(ops.PreSeriesUpgradeEvent)
    def pre_series_upgrade() -> Event:  # ruff: ignore[undocumented-public-method]
        return Event('pre_series_upgrade')

    @staticmethod
    @_copy_doc(ops.PostSeriesUpgradeEvent)
    def post_series_upgrade() -> Event:  # ruff: ignore[undocumented-public-method]
        return Event('post_series_upgrade')

    @staticmethod
    @_copy_doc(ops.LeaderElectedEvent)
    def leader_elected() -> Event:  # ruff: ignore[undocumented-public-method]
        return Event('leader_elected')

    @staticmethod
    @_copy_doc(ops.SecretChangedEvent)
    def secret_changed(secret: Secret) -> Event:  # ruff: ignore[undocumented-public-method]
        if secret.owner:
            raise ValueError(
                'This unit will never receive secret-changed for a secret it owns.',
            )
        return Event('secret_changed', _secret=secret)

    @staticmethod
    @_copy_doc(ops.SecretExpiredEvent)
    def secret_expired(secret: Secret, *, revision: int) -> Event:  # ruff: ignore[undocumented-public-method]
        if not secret.owner:
            raise ValueError(
                'This unit will never receive secret-expire for a secret it does not own.',
            )
        return Event('secret_expired', _secret=secret, _secret_revision=revision)

    @staticmethod
    @_copy_doc(ops.SecretRotateEvent)
    def secret_rotate(secret: Secret) -> Event:  # ruff: ignore[undocumented-public-method]
        if not secret.owner:
            raise ValueError(
                'This unit will never receive secret-rotate for a secret it does not own.',
            )
        return Event('secret_rotate', _secret=secret)

    @staticmethod
    @_copy_doc(ops.SecretRemoveEvent)
    def secret_remove(secret: Secret, *, revision: int) -> Event:  # ruff: ignore[undocumented-public-method]
        if not secret.owner:
            raise ValueError(
                'This unit will never receive secret-removed for a secret it does not own.',
            )
        return Event('secret_remove', _secret=secret, _secret_revision=revision)

    @staticmethod
    def collect_app_status() -> Event:
        """Event triggered at the end of every hook to collect app statuses for evaluation."""
        return Event('collect_app_status')

    @staticmethod
    def collect_unit_status() -> Event:
        """Event triggered at the end of every hook to collect unit statuses for evaluation."""
        return Event('collect_unit_status')

    @staticmethod
    @_copy_doc(ops.RelationCreatedEvent)
    def relation_created(relation: RelationBase) -> Event:  # ruff: ignore[undocumented-public-method]
        return Event(f'{relation.endpoint}_relation_created', _relation=relation)

    @staticmethod
    @_copy_doc(ops.RelationJoinedEvent)
    def relation_joined(  # ruff: ignore[undocumented-public-method]
        relation: RelationBase,
        *,
        remote_unit: int | None = None,
    ) -> Event:
        return Event(
            f'{relation.endpoint}_relation_joined',
            _relation=relation,
            _relation_remote_unit_id=remote_unit,
        )

    @staticmethod
    @_copy_doc(ops.RelationChangedEvent)
    def relation_changed(  # ruff: ignore[undocumented-public-method]
        relation: RelationBase,
        *,
        remote_unit: int | None = None,
    ) -> Event:
        return Event(
            f'{relation.endpoint}_relation_changed',
            _relation=relation,
            _relation_remote_unit_id=remote_unit,
        )

    @staticmethod
    @_copy_doc(ops.RelationDepartedEvent)
    def relation_departed(  # ruff: ignore[undocumented-public-method]
        relation: RelationBase,
        *,
        remote_unit: int | None = None,
        departing_unit: int | None = None,
    ) -> Event:
        return Event(
            f'{relation.endpoint}_relation_departed',
            _relation=relation,
            _relation_remote_unit_id=remote_unit,
            _relation_departed_unit_id=departing_unit,
        )

    @staticmethod
    @_copy_doc(ops.RelationBrokenEvent)
    def relation_broken(relation: RelationBase) -> Event:  # ruff: ignore[undocumented-public-method]
        return Event(f'{relation.endpoint}_relation_broken', _relation=relation)

    @staticmethod
    @_copy_doc(ops.StorageAttachedEvent)
    def storage_attached(storage: Storage) -> Event:  # ruff: ignore[undocumented-public-method]
        return Event(f'{storage.name}_storage_attached', _storage=storage)

    @staticmethod
    @_copy_doc(ops.StorageDetachingEvent)
    def storage_detaching(storage: Storage) -> Event:  # ruff: ignore[undocumented-public-method]
        return Event(f'{storage.name}_storage_detaching', _storage=storage)

    @staticmethod
    @_copy_doc(ops.PebbleReadyEvent)
    def pebble_ready(container: Container) -> Event:  # ruff: ignore[undocumented-public-method]
        return Event(f'{container.name}_pebble_ready', _container=container)

    @staticmethod
    @_copy_doc(ops.PebbleCustomNoticeEvent)
    def pebble_custom_notice(container: Container, notice: Notice) -> Event:  # ruff: ignore[undocumented-public-method]
        return Event(
            f'{container.name}_pebble_custom_notice',
            _container=container,
            _notice=notice,
        )

    @staticmethod
    @_copy_doc(ops.PebbleCheckFailedEvent)
    def pebble_check_failed(container: Container, info: CheckInfo) -> Event:  # ruff: ignore[undocumented-public-method]
        return Event(
            f'{container.name}_pebble_check_failed',
            _container=container,
            _check_info=info,
        )

    @staticmethod
    @_copy_doc(ops.PebbleCheckRecoveredEvent)
    def pebble_check_recovered(container: Container, info: CheckInfo) -> Event:  # ruff: ignore[undocumented-public-method]
        return Event(
            f'{container.name}_pebble_check_recovered',
            _container=container,
            _check_info=info,
        )

    @staticmethod
    @_copy_doc(ops.ActionEvent)
    def action(  # ruff: ignore[undocumented-public-method]
        name: str,
        params: Mapping[str, AnyJson] | None = None,
        id: str | None = None,
    ) -> Event:
        kwargs: dict[str, Any] = {}
        if params:
            kwargs['params'] = params
        if id:
            kwargs['id'] = id
        return Event(f'{name}_action', _action=_Action(name, **kwargs))

    @staticmethod
    def custom(
        event: ops.BoundEvent,
        *args: Any,
        **kwargs: Any,
    ) -> Event:
        """Event triggered by a charm library.

        For example, suppose that a library uses a ``DatabaseRequirer`` object
        to emit a ``DatabaseReadyEvent`` event, with charm code::

            class MyCharm(ops.CharmBase):
                def __init__(self, framework: ops.Framework):
                    super().__init__(framework)
                    self.db = DatabaseRequirer(self, 'db-relation')
                    framework.observe(self.db.on.ready, self._on_db_ready)

        To emit a ``DatabaseReadyEvent`` event::

            ctx.run(ctx.on.custom(
                DatabaseRequirer.on.ready, 1, 2, foo='bar'
            ), state)

        Custom events do not have access to the Juju context of the originating
        hook event.

        If the custom event takes more arguments than an :attr:`ops.Handle`,
        pass these as additional arguments to ``custom()``. Any of these
        arguments that are State components (such as
        :attr:`ops.testing.Relation`) will be converted to their ops
        counterparts (such as :attr:`ops.Relation`).
        """
        if issubclass(event.event_type, ops.HookEvent):
            raise ValueError(
                'custom events should subclass EventBase directly - testing events that inherit '
                'from a Juju hook event must be done by running the underlying Juju event, for '
                'example: ctx.run(ctx.on.relation_changed(relation), state)'
            )
        return Event(
            f'{{custom}}.{type(event.emitter).__name__}.{event.event_kind}',
            _custom_event=event,
            _custom_event_args=args,
            _custom_event_kwargs=kwargs,
        )


class Context(Generic[CharmType]):
    """Testing context in which events are emitted.

    The ``Context`` represents a charm's execution context, simulated for the
    test execution. It is the main entry point to running a test, and contains:

    - the charm source code being executed
    - the metadata files associated with it
    - a charm project repository root
    - metadata about the Juju environment being simulated (version, unit name, and so on)

    After you have instantiated ``Context``, typically you will call :meth:`run()` to execute the
    charm once, write any assertions you like on the output state returned by the call, write any
    assertions you like on the ``Context`` attributes, then discard the ``Context``.

    Each ``Context`` instance is in principle designed to be single-use:
    ``Context`` is not cleaned up automatically between charm runs.

    Any side effects generated by executing the charm, that are not part of the mocked Juju
    ``State``, are also stored in the ``Context``:

    - :attr:`juju_log`
    - :attr:`app_status_history`
    - :attr:`unit_status_history`
    - :attr:`workload_version_history`
    - :attr:`removed_secret_revisions`
    - :attr:`requested_storages`
    - :attr:`emitted_events`
    - :attr:`action_logs`
    - :attr:`action_results`
    - :attr:`trace_data`

    This allows you to write assertions not only on the output state, but also, to some
    extent, on the path the charm took to get there.

    A typical test will look like::

        from charm import MyCharm, MyCustomEvent  # noqa

        def test_foo():
            # Arrange: set the context up
            ctx = Context(MyCharm)
            # Act: prepare the state and emit an event
            state_out = ctx.run(ctx.on.update_status(), State())
            # Assert: verify the output state is what you think it should be
            assert state_out.unit_status == ActiveStatus('foobar')
            # Assert: verify the Context contains what you think it should
            assert len(ctx.emitted_events) == 4
            assert isinstance(ctx.emitted_events[3], MyCustomEvent)

    If you need access to the charm object that will handle the event, use the
    class in a ``with`` statement, like::

        def test_foo():
            ctx = Context(MyCharm)
            with ctx(ctx.on.start(), State()) as mgr:
                mgr.charm._some_private_setup()
                mgr.run()
                assert mgr.charm._some_private_attribute == "bar"

    Note that you can't call ``run()`` multiple times. The context 'pauses' ops
    right before emitting the event, but otherwise this is a regular test; you
    can't emit multiple events in a single charm execution.
    """

    app_name: str
    """The name of the application that this charm is deployed as."""

    unit_id: int
    """The unit ID that this charm is deployed to."""

    juju_version: str
    """The Juju model version being simulated."""

    juju_log: list[JujuLogLine]
    """A record of what the charm has sent to juju-log"""

    app_trusted: bool
    """Whether the charm has Juju trust.

    Juju trust means deployed with ``--trust`` or added with ``juju trust``.
    """

    app_status_history: list[_EntityStatus]
    """A record of the app statuses the charm has set.

    Assert that the charm has followed the expected path by checking the app
    status history like so::

        ctx = Context(MyCharm)
        state_out = ctx.run(ctx.on.start(), State())
        assert ctx.app_status_history == [
            UnknownStatus(),
            MaintenanceStatus('...'),
        ]
        assert state_out.app_status == ActiveStatus()

    Note that the *current* status is **not** in the app status history.
    """

    unit_status_history: list[_EntityStatus]
    """A record of the unit statuses the charm has set.

    Assert that the charm has followed the expected path by checking the unit
    status history like so::

        ctx = Context(MyCharm)
        state_out = ctx.run(ctx.on.start(), State())
        assert ctx.unit_status_history == [
            UnknownStatus(),
            MaintenanceStatus('...'),
            WaitingStatus('...'),
        ]
        assert state_out.unit_status == ActiveStatus()

    Note that the *current* status is **not** in the unit status history.

    Also note that, unless you initialise the State with a preexisting status,
    the first status in the history will always be ``unknown``.
    """

    exec_history: dict[str, list[ExecArgs]]
    """A record of the exec calls made by the charm."""

    workload_version_history: list[str]
    """A record of the workload versions the charm has set.

    Assert that the charm has set one or more workload versions during a hook
    execution::

        ctx = Context(MyCharm)
        ctx.run(ctx.on.start(), State())
        assert ctx.workload_version_history == ['1', '1.2', '1.5']

    Note that the *current* version is **not** in the version history.
    """

    removed_secret_revisions: list[int]
    """A record of the secret revisions the charm has removed"""

    emitted_events: list[ops.EventBase]
    """A record of the events (including custom) that the charm has processed.

    You can configure which events will be captured by passing the following
    arguments to ``Context``:

    -  `capture_deferred_events`: If you want to include re-emitted deferred events.
    -  `capture_framework_events`: If you want to include Ops framework events.

    For example::

        def test_emitted():
            ctx = Context(
                MyCharm,
                capture_deferred_events=True,
                capture_framework_events=True,
            )
            deferred = ctx.on.update_status().deferred(MyCharm._on_foo)
            ctx.run(ctx.on.start(), State(deferred=[deferred]))

            assert len(ctx.emitted_events) == 5
            assert [e.handle.kind for e in ctx.emitted_events] == [
                'update_status',
                'start',
                'collect_unit_status',
                'pre_commit',
                'commit',
            ]
    """

    requested_storages: dict[str, int]
    """A record of the storages the charm has requested"""

    trace_data: list[ReadableSpan]
    """Trace data generated during the last run.

    Each entry is a :py:class:`opentelemetry.sdk.trace.ReadableSpan`. Tests should not
    rely on the order of this list. Rather, tests could validate parent/child relationships
    or containment by start and end timestamps.
    """

    action_logs: list[str]
    """The logs associated with the action output.

    These are set by the charm with :meth:`ops.ActionEvent.log` and will be empty
    when handling a non-action event.
    """

    action_results: dict[str, Any] | None
    """A key-value mapping assigned by the charm as a result of the action.

    This will be ``None`` if the charm never calls :meth:`ops.ActionEvent.set_results`
    """

    charm_root: str | pathlib.Path | None
    """The charm root directory to use when executing the charm.

    Before running the event, the charm's metadata, config, and action YAML files are
    copied to the charm root. If ``charm_root`` is None, then a temporary directory is
    created and used. To set up the charm root directory with other files, pass in the location of
    the directory to use. If a ``charm_root`` is provided, the tests are also able to inspect the
    content of the directory after the event has run, unlike the temporary directory, which is
    automatically deleted after the run.
    """

    on: CharmEvents
    """The events that this charm can respond to.

    Use this when calling :meth:`run` to specify the event to emit.
    """

    def __init__(
        self,
        charm_type: type[CharmType],
        meta: dict[str, Any] | None = None,
        *,
        actions: dict[str, Any] | None = None,
        config: dict[str, Any] | None = None,
        charm_root: str | pathlib.Path | None = None,
        juju_version: str = _DEFAULT_JUJU_VERSION,
        capture_deferred_events: bool = False,
        capture_framework_events: bool = False,
        app_name: str | None = None,
        unit_id: int | None = 0,
        machine_id: str | None = None,
        availability_zone: str | None = None,
        principal_unit: str | None = None,
        app_trusted: bool = False,
    ):
        """Represents a simulated charm's execution context.

        If the charm, say, expects a ``./src/foo/bar.yaml`` file present relative to the
        execution cwd, you need to use the ``charm_root`` argument. For example::

            import tempfile
            virtual_root = tempfile.TemporaryDirectory()
            local_path = Path(local_path.name)
            (local_path / 'foo').mkdir()
            (local_path / 'foo' / 'bar.yaml').write_text('foo: bar')
            Context(... charm_root=virtual_root).run(...)

        :arg charm_type: the :class:`ops.CharmBase` subclass to handle the event.
        :arg meta: charm metadata to use. Needs to be a valid metadata.yaml format (as a dict).
            Alternatively, can be a full ``charmcraft.yaml`` dict, in which case ``config`` and
            ``actions`` will be automatically extracted from it (if not explicitly provided).
            Otherwise, if no meta, actions, or config were provided, will be loaded from the
            ``charmcraft.yaml`` file in the charm root (falling back to ``metadata.yaml``).
            If the charm metadata contains an ``extensions`` key (for example,
            ``extensions: [flask-framework]``), the extension's metadata,
            config, and actions will be automatically merged in. As with
            ``charmcraft pack``, an extension that provides config or actions
            can't be combined with separately specified ``config`` or ``actions``.
        :arg actions: charm actions to use. Needs to be a valid actions.yaml format (as a dict).
            If none is provided, will be extracted from ``meta`` if present.
            Otherwise, if no meta, actions, or config were provided, will be loaded from the
            ``charmcraft.yaml`` file in the charm root (falling back to ``actions.yaml``).
        :arg config: charm config to use. Needs to be a valid config.yaml format (as a dict).
            If none is provided, will be extracted from ``meta`` if present
            Otherwise, if no meta, actions, or config were provided, will be loaded from the
            ``charmcraft.yaml`` file in the charm root (falling back to ``config.yaml``).
        :arg juju_version: Juju agent version to simulate.
        :arg app_name: App name that this charm is deployed as. Defaults to the charm name as
            defined in the metadata.
        :arg unit_id: Unit ID that this charm is deployed as, surfaced to the charm in the
            JUJU_UNIT_NAME envvar. Defaults to 0 if unset.
        :arg machine_id: Juju Machine ID that this charm is deployed onto,
            surfaced to the charm as the JUJU_MACHINE_ID envvar.
            Only applicable to machine charms. Unset by default.
        :arg availability_zone: Juju availability zone that this charm is deployed to,
            surfaced to the charm as the JUJU_AVAILABILITY_ZONE envvar.
            Unset by default.
        :arg principal_unit: Juju principal unit name for subordinate charms,
            surfaced to the charm as the JUJU_PRINCIPAL_UNIT envvar.
            Only applicable to subordinate charms. Unset by default.
        :arg app_trusted: whether the charm has Juju trust (deployed with ``--trust`` or added with
            ``juju trust``).
        :arg charm_root: virtual charm filesystem root the charm will be executed with.
        """
        if not any((meta, actions, config)):
            logger.debug('Autoloading charmspec...')
            try:
                spec: _CharmSpec[CharmType] = _CharmSpec.autoload(charm_type)
            except MetadataNotFoundError as e:
                raise ContextSetupError(
                    f'Cannot setup scenario with `charm_type`={charm_type}. '
                    f'Did you forget to pass `meta` to this Context?',
                ) from e

        else:
            meta = copy.deepcopy(meta) if meta else {'name': str(charm_type.__name__)}
            if actions is not None and 'actions' in meta:
                raise ValueError('Cannot specify actions in both charmcraft.yaml and separately')
            if config is not None and 'config' in meta:
                raise ValueError('Cannot specify config in both charmcraft.yaml and separately')
            extensions = meta.pop('extensions', None)
            if extensions:
                _check_extensions_allow(extensions, actions=actions, config=config)
                # Point any warning at the code that created the Context.
                _apply_extensions(meta, extensions, stacklevel=2)
            actions = copy.deepcopy(actions) if actions is not None else meta.pop('actions', None)
            config = copy.deepcopy(config) if config is not None else meta.pop('config', None)
            spec = _CharmSpec(charm_type=charm_type, meta=meta, actions=actions, config=config)

        self._charm_spec = spec
        self.charm_root = charm_root
        self.juju_version = juju_version
        if juju_version.split('.')[0] == '2':
            logger.warning(
                'Juju 2.x is closed and unsupported. You may encounter inconsistencies.',
            )

        # If neither ``app_name`` nor a ``name`` in the charm metadata is
        # provided, fall back to an empty string. Raising here would prevent
        # tests from asserting on the downstream failure that Ops raises when
        # it later looks up the missing metadata (see
        # ``test_init_and_run_with_bad_meta``).
        self.app_name = app_name or self._charm_spec.meta.get('name', '')
        self.unit_id = 0 if unit_id is None else unit_id
        self._machine_id = machine_id
        self._availability_zone = availability_zone
        self._principal_unit = principal_unit
        self.app_trusted = app_trusted
        # Allocate the per-context tempdir for simulated container/storage roots.
        # We use mkdtemp + weakref.finalize rather than tempfile.TemporaryDirectory
        # so that fallback GC-time cleanup doesn't emit a ResourceWarning when a
        # Context isn't used as a context manager. Callers should still prefer
        # `with Context(...) as ctx:` (or call ctx.close()) for eager cleanup.
        self._tmp_path = pathlib.Path(tempfile.mkdtemp(prefix='scenario-'))
        self._tmp_finalizer = weakref.finalize(self, shutil.rmtree, str(self._tmp_path), True)

        # config for what events to be captured in emitted_events.
        self.capture_deferred_events = capture_deferred_events
        self.capture_framework_events = capture_framework_events

        # streaming side effects from running an event
        self.juju_log: list[JujuLogLine] = []
        self.app_status_history: list[_EntityStatus] = []
        self.unit_status_history: list[_EntityStatus] = []
        self.exec_history: dict[str, list[ExecArgs]] = {}
        self.workload_version_history: list[str] = []
        self.removed_secret_revisions: list[int] = []
        self.emitted_events: list[ops.EventBase] = []
        self.requested_storages: dict[str, int] = {}
        self.trace_data = []

        # set by Runtime.exec() in self._run()
        self._output_state: State | None = None

        # operations (and embedded tasks) from running actions
        self.action_logs: list[str] = []
        self.action_results: dict[str, Any] | None = None
        self._action_failure_message: str | None = None

        # Set by the isolated worker, to tell the charm's exceptions from Scenario's.
        self._mark_charm_errors = False

        self.on = CharmEvents()

    @property
    @deprecated('Use State.from_context to generate a State from charm metadata.', stacklevel=2)
    def charm_spec(self):
        """Deprecated property for accessing the Context's charm specification.

        The ``_CharmSpec`` class is private and intended for internal use only.
        ``Context.charm_spec`` will be removed in a future major version.

        Consider accessing the charm class or metadata directly, or using
        :meth:`State.from_context` to generate a ``State`` from your charm's metadata.
        """
        return self._charm_spec

    def _set_output_state(self, output_state: State):
        """Hook for Runtime to set the output state."""
        self._output_state = output_state

    def _get_container_root(self, container_name: str):
        """Get the path to a tempdir where this container's simulated root will live."""
        return self._tmp_path / 'containers' / container_name

    def _get_storage_root(self, name: str, index: int) -> pathlib.Path:
        """Get the path to a tempdir where this storage's simulated root will live."""
        storage_root = self._tmp_path / 'storages' / f'{name}-{index}'
        # in the case of _get_container_root, _MockPebbleClient will ensure the dir exists.
        storage_root.mkdir(parents=True, exist_ok=True)
        return storage_root

    def _record_status(self, state: State, is_app: bool):
        """Record the previous status before a status change."""
        if is_app:
            self.app_status_history.append(state.app_status)
        else:
            self.unit_status_history.append(state.unit_status)

    def close(self) -> None:
        """Delete the temporary directory used for simulated container and storage roots.

        Prefer using the Context as a context manager (``with Context(...) as ctx:``),
        or call ``close()`` when you're done with it. This is especially important
        when running tests with ``-W error``, where leaving cleanup to the garbage
        collector can clash with pytest's teardown. If you do neither, the
        temporary directory is still removed when the Context is garbage-collected.
        """
        if self._tmp_finalizer.alive:
            self._tmp_finalizer()

    def __enter__(self) -> Context[CharmType]:
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()

    def __call__(self, event: Event, state: State) -> Manager[CharmType]:
        """Context manager to introspect live charm object before and after the event is emitted.

        Usage::

            ctx = Context(MyCharm)
            with ctx(ctx.on.start(), State()) as mgr:
                mgr.charm._some_private_setup()
                mgr.run()  # this will fire the event
                assert mgr.charm._some_private_attribute == "bar"  # noqa

        Args:
            event: the event that the charm will respond to.
            state: the :class:`State` instance to use when handling the event.
        """
        return Manager(self, event, state)

    def run_action(self, action: str, state: State):
        """Use `run()` instead.

        :private:
        """
        raise AttributeError(
            f'call with `ctx.run`, like `ctx.run(ctx.on.action({action!r})` '
            'and find the results in `ctx.action_results`',
        )

    def run(self, event: Event, state: State) -> State:
        """Trigger a charm execution with an event and a State.

        Calling this function will call ``ops.main`` and set up the context according to the
        specified :class:`State`, then emit the event on the charm.

        :arg event: the event that the charm will respond to. Use the :attr:`on` attribute to
            specify the event; for example: ``ctx.on.start()``.
        :arg state: the :class:`State` instance to use as data source for the hook command
            calls that the charm will invoke when handling the event.
        """
        _check_event(event)
        with self._run(event=event, state=state) as ops:
            ops.run()
        # We know that the output state will have been set by this point,
        # so let the type checkers know that too.
        assert self._output_state is not None
        return self._output_state

    @contextmanager
    def _run(self, event: Event, state: State):
        runtime = Runtime(
            app_name=self.app_name,
            charm_spec=self._charm_spec,
            juju_version=self.juju_version,
            charm_root=self.charm_root,
            unit_id=self.unit_id,
            machine_id=self._machine_id,
            availability_zone=self._availability_zone,
            principal_unit=self._principal_unit,
        )
        if event._action:
            # Reset the logs, failure status, and results, in case the context
            # is reused.
            self.action_logs.clear()
            if self.action_results is not None:
                self.action_results.clear()
            self._action_failure_message = None

        with runtime.exec(
            state=state,
            event=event,
            context=self,
        ) as ops:
            yield ops

        if event._action and self._action_failure_message is not None:
            raise ActionFailed(
                self._action_failure_message,
                state=self._output_state,  # type: ignore
            )

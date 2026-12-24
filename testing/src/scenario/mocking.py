# Copyright 2023 Canonical Ltd.
# See LICENSE file for licensing details.

"""Juju and Pebble mocking.

This module contains mocks for the Juju and Pebble APIs that are used by ops
to interact with the Juju controller and the Pebble service manager.
"""

from __future__ import annotations

import copy
import datetime
import errno
import functools
import inspect
import io
import shlex
import shutil
import uuid
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Any,
    BinaryIO,
    Literal,
    NoReturn,
    TextIO,
    TypeVar,
    cast,
    get_args,
)

from ops import (
    JujuContext,
    JujuVersion,
    ModelError,
    RelationNotFoundError,
    SecretInfo,
    SecretNotFoundError,
    SecretRotate,
    pebble,
)
from ops._private.harness import ExecArgs, _TestingPebbleClient
from ops.model import CloudSpec as CloudSpec_Ops
from ops.model import Port as Port_Ops
from ops.model import Secret as Secret_Ops  # lol
from ops.model import (
    _format_action_result_dict,
    _ModelBackend,
    _SettableStatusName,
)
from ops.pebble import Client, ExecError

from . import _juju_unit_settings
from .errors import ActionMissingFromContextError
from .logger import logger as scenario_logger
from .state import (
    CharmType,
    CheckInfo,
    JujuLogLine,
    Mount,
    Notice,
    PeerRelation,
    Relation,
    RelationBase,
    ServiceBehaviour,
    ServiceFailureMode,
    ServiceStart,
    Storage,
    SubordinateRelation,
    _EntityStatus,
    _port_cls_by_protocol,
    _RawPortProtocolLiteral,
)

if TYPE_CHECKING:  # pragma: no cover
    from .context import Context
    from .state import Container as ContainerSpec
    from .state import Event, Exec, Secret, State, _CharmSpec

logger = scenario_logger.getChild('mocking')


def _rfc3339_now() -> str:
    """An RFC3339 timestamp for the current time, for synthesised Pebble task logs."""
    return datetime.datetime.now(tz=datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


class _MockExecProcess:
    def __init__(
        self,
        change_id: int,
        args: ExecArgs,
        return_code: int,
        stdin: TextIO | io.BytesIO | None,
        stdout: TextIO | io.BytesIO | None,
        stderr: TextIO | io.BytesIO | None,
        io_error: Exception | None,
    ):
        self._change_id = change_id
        self._args = args
        self._return_code = return_code
        self._waited = False
        self.stdin = stdin
        self.stdout = stdout
        self.stderr = stderr
        self._io_error = io_error

    def __del__(self):
        if not self._waited:
            self._close_stdin()

    def _close_stdin(self):
        if self._args.stdin is None and self.stdin is not None:
            self.stdin.seek(0)
            self._args.stdin = self.stdin.read()

    def wait(self):
        """Wait for the (mock) process to finish."""
        self._close_stdin()
        self._waited = True
        if self._io_error is not None:
            raise self._io_error
        if self._return_code != 0:
            raise ExecError(list(self._args.command), self._return_code, None, None)

    def wait_output(self):
        """Wait for the (mock) process to finish and return tuple of (stdout, stderr)."""
        self._close_stdin()
        self._waited = True
        if self._io_error is not None:
            raise self._io_error
        stdout = self.stdout.read() if self.stdout is not None else None
        stderr = self.stderr.read() if self.stderr is not None else None
        if self._return_code != 0:
            raise ExecError(
                list(self._args.command),
                self._return_code,
                stdout,  # type: ignore
                stderr,  # type: ignore
            )
        return stdout, stderr

    def send_signal(self, sig: int | str) -> NoReturn:
        """Send the given signal to the (mock) process."""
        raise NotImplementedError()


_NOT_GIVEN = object()  # non-None default value sentinel


def _copy_results(results: Mapping[str, Any]) -> dict[str, Any]:
    # Juju only receives the structure of the results: nested mappings are
    # flattened and every other value is formatted into a string. Copying the
    # nested mappings is enough, and avoids copying ops objects such as
    # relation data, which cannot be deep-copied.
    return {
        key: _copy_results(cast('Mapping[str, Any]', value))
        if isinstance(value, Mapping)
        else value
        for key, value in results.items()
    }


# The on-success and on-failure actions that make Pebble shut itself down
# rather than act on the service. Which kind of shutdown each one is (success
# or failure) makes no difference within a hook: either way the daemon goes away.
_SHUTDOWN_ACTIONS = frozenset({'shutdown', 'success-shutdown', 'failure-shutdown'})

# A running service's status. The state can have it as a string rather than a
# ServiceStatus.
_ACTIVE_STATUSES = (pebble.ServiceStatus.ACTIVE, pebble.ServiceStatus.ACTIVE.value)

_F = TypeVar('_F', bound=Callable[..., Any])


def _hook_command(cmd: str, *params: str, **renamed: str) -> Callable[[_F], _F]:
    """Add the note that ops adds to a ModelError from a failed hook command.

    Record the same arguments as ops does under Juju. Each of ``params`` is a
    parameter of the decorated method, recorded under its own name, and each of
    ``renamed`` maps the name that ops records to the parameter holding the value.

    The note is added to any ModelError the method raises, including errors
    from the mock's own checks. Where ops would raise before running the hook
    command, such as for an invalid status name, the ops API rejects the call
    before it reaches the mock.
    """

    def decorator(func: _F) -> _F:
        signature = inspect.signature(func)

        @functools.wraps(func)
        def wrapper(self: _MockModelBackend, *args: Any, **kwargs: Any) -> Any:
            try:
                return func(self, *args, **kwargs)
            except ModelError as e:
                bound = signature.bind(self, *args, **kwargs)
                bound.apply_defaults()
                trace = {name: bound.arguments[name] for name in params}
                trace.update({key: bound.arguments[name] for key, name in renamed.items()})
                self._add_hook_command_note(e, cmd, trace)
                raise

        return cast('_F', wrapper)

    return decorator


_RESERVED_ACTION_RESULT_KEYS = frozenset({
    'stdout',
    'stdout-encoding',
    'stderr',
    'stderr-encoding',
})


def _insert_defaults(params: dict[str, Any], properties: dict[str, Any]) -> None:
    """Fill in the defaults that ``params`` is missing, including inside objects, as Juju does."""
    for name, schema in properties.items():
        if name in params:
            if isinstance(params[name], dict):
                _insert_defaults(params[name], schema.get('properties', {}))
        elif 'default' in schema:
            params[name] = copy.deepcopy(schema['default'])
        elif 'properties' in schema:
            defaults: dict[str, Any] = {}
            _insert_defaults(defaults, schema['properties'])
            if defaults:
                params[name] = defaults


# pyright: reportIncompatibleMethodOverride=false
class _MockModelBackend(_ModelBackend):
    def __init__(
        self,
        state: State,
        event: Event,
        charm_spec: _CharmSpec[CharmType],
        context: Context[CharmType],
        juju_context: JujuContext,
    ):
        super().__init__(juju_context=juju_context)
        self._state = state
        self._event = event
        self._context = context
        self._charm_spec = charm_spec

    def opened_ports(self) -> set[Port_Ops]:
        return {
            Port_Ops(protocol=port.protocol, port=port.port) for port in self._state.opened_ports
        }

    def open_port(
        self,
        protocol: _RawPortProtocolLiteral,
        port: int | None = None,
    ):
        port_ = _port_cls_by_protocol[protocol](port=port)  # type: ignore
        ports = set(self._state.opened_ports)
        if port_ not in ports:
            ports.add(port_)
        if ports != self._state.opened_ports:
            self._state._update_opened_ports(frozenset(ports))

    def close_port(
        self,
        protocol: _RawPortProtocolLiteral,
        port: int | None = None,
    ):
        port_ = _port_cls_by_protocol[protocol](port=port)  # type: ignore
        ports = set(self._state.opened_ports)
        if port_ in ports:
            ports.remove(port_)
        if ports != self._state.opened_ports:
            self._state._update_opened_ports(frozenset(ports))

    def get_pebble(self, socket_path: str) -> Client:
        container_name = socket_path.split('/')[
            3
        ]  # /charm/containers/<container_name>/pebble.socket
        container_root = self._context._get_container_root(container_name)
        mounts: Mapping[str, Mount]
        try:
            mounts = self._state.get_container(container_name).mounts
        except KeyError:
            # container not defined in state.
            mounts = {}

        return cast(
            'Client',
            _MockPebbleClient(
                socket_path=socket_path,
                container_root=container_root,
                mounts=mounts,
                state=self._state,
                event=self._event,
                charm_spec=self._charm_spec,
                context=self._context,
                container_name=container_name,
            ),
        )

    def _get_relation_by_id(self, rel_id: int, relation_name: str | None = None) -> RelationBase:
        try:
            relation = self._state.get_relation(rel_id)
        except KeyError:
            raise RelationNotFoundError() from None
        if relation_name is not None and relation.endpoint != relation_name:
            # Mimic Juju's behaviour when given a mismatched ``endpoint:id``.
            raise RelationNotFoundError()
        return relation

    def _check_secrets_available(self, command: str):
        version = JujuVersion(self._context.juju_version)
        if version.has_secrets:
            return
        if version.major < 3:
            # The secret hook commands don't exist, so match what ops raises.
            raise FileNotFoundError(
                errno.ENOENT,
                f'No such file or directory (Juju {version} has no secret hook commands: '
                'set Context.juju_version to 3.0.3 or later to use secrets)',
                command,
            )
        # The hook commands exist, but they changed in 3.0.2 and 3.0.3, and ops
        # only supports secrets from 3.0.3.
        raise ModelError(
            f'secrets in Juju {version} work differently from later versions, so ops.testing '
            'only simulates them from Juju 3.0.3: set Context.juju_version to 3.0.3 or later',
        )

    def _get_secret(self, id: str | None = None, label: str | None = None):
        canonicalize_id = Secret_Ops._canonicalize_id

        if id:
            # in scenario, you can create Secret(id="foo"),
            # but ops.Secret will prepend a "secret:" prefix to that ID.
            # we allow getting secret by either version.
            secrets = [
                s
                for s in self._state.secrets
                if canonicalize_id(s.id, model_uuid=self._state.model.uuid)
                == canonicalize_id(id, model_uuid=self._state.model.uuid)
            ]
            if not secrets:
                raise SecretNotFoundError(id)
            return secrets[0]

        if label:
            try:
                return self._state.get_secret(label=label)
            except KeyError:
                raise SecretNotFoundError(label) from None

        # if all goes well, this should never be reached. ops.model.Secret will check upon
        # instantiation that either an id or a label are set, and raise a TypeError if not.
        raise RuntimeError('need id or label.')

    def _check_app_data_access(self, is_app: bool):
        if not isinstance(is_app, bool):
            raise TypeError('is_app parameter to relation_get must be a boolean')

        if not is_app:
            return

        version = JujuVersion(self._context.juju_version)
        if not version.has_app_data():
            raise RuntimeError(
                f'setting application data is not supported on Juju version {version}',
            )

    @_hook_command(
        'relation-get', 'relation_id', endpoint='relation_name', unit='member_name', app='is_app'
    )
    def relation_get(
        self,
        relation_id: int,
        member_name: str,
        is_app: bool,
        *,
        relation_name: str | None = None,
    ):
        self._check_app_data_access(is_app)
        data = self._relation_get(
            relation_id, member_name=member_name, is_app=is_app, relation_name=relation_name
        )
        if is_app:
            return dict(data)
        # Juju writes some keys to each unit databag itself. They aren't in the
        # state unless the test or the charm put them there, so fill in any
        # that are missing. Values in the state win.
        relation = self._get_relation_by_id(relation_id, relation_name)
        juju_version = JujuVersion(self._context.juju_version)
        if member_name == self.unit_name:
            managed = _juju_unit_settings.local_unit_keys(
                self._state, relation.endpoint, juju_version
            )
        else:
            unit_id = int(member_name.split('/')[-1])
            managed = _juju_unit_settings.remote_unit_keys(
                self._state, relation, unit_id, juju_version
            )
        return {**managed, **data}

    def _relation_get(
        self,
        relation_id: int,
        member_name: str,
        is_app: bool,
        relation_name: str | None = None,
    ):
        relation = self._get_relation_by_id(relation_id, relation_name)
        if is_app and member_name == self.app_name:
            return relation.local_app_data
        if is_app:
            if isinstance(relation, PeerRelation):
                return relation.local_app_data
            if isinstance(relation, (Relation, SubordinateRelation)):
                return relation.remote_app_data
            raise TypeError('relation_get: unknown relation type')
        if member_name == self.unit_name:
            return relation.local_unit_data

        unit_id = int(member_name.split('/')[-1])
        return relation._get_databag_for_remote(unit_id)

    @_hook_command('relation-model-get', 'relation_id', endpoint='relation_name')
    def relation_model_get(
        self, relation_id: int, *, relation_name: str | None = None
    ) -> dict[str, Any]:
        if JujuVersion(self._context.juju_version) < '3.6.2':
            raise ModelError('Relation.remote_model is only available on Juju >= 3.6.2')

        relation = self._get_relation_by_id(relation_id, relation_name)
        # Only Relation has remote_model_uuid, not the other subclasses of RelationBase.
        if isinstance(relation, Relation) and relation.remote_model_uuid is not None:
            uuid = relation.remote_model_uuid
        else:
            uuid = self._state.model.uuid
        return {'uuid': uuid}

    def is_leader(self):
        return self._state.leader

    def status_get(self, *, is_app: bool = False):
        status = self._state.app_status if is_app else self._state.unit_status
        return {'status': status.name, 'message': status.message}

    def relation_ids(self, relation_name: str):
        return [rel.id for rel in self._state.relations if rel.endpoint == relation_name]

    @_hook_command('relation-list', 'relation_id', endpoint='relation_name')
    def relation_list(
        self, relation_id: int, *, relation_name: str | None = None
    ) -> tuple[str, ...]:
        relation = self._get_relation_by_id(relation_id, relation_name)

        if isinstance(relation, PeerRelation):
            # The current unit should never be in `peers_data`, and there is a
            # consistency check to enforce that, but in case something has gone
            # wrong, filter it out to match Juju's behaviour.
            this_unit = int(self.unit_name.split('/')[-1])
            units = tuple(
                f'{self.app_name}/{unit_id}'
                for unit_id in relation.peers_data
                if unit_id != this_unit
            )
        else:
            remote_name = self.relation_remote_app_name(relation_id, relation_name=relation_name)
            units = tuple(f'{remote_name}/{unit_id}' for unit_id in relation._remote_unit_ids)
        return self._without_departed_units(relation, units)

    def _without_departed_units(
        self, relation: RelationBase, units: tuple[str, ...]
    ) -> tuple[str, ...]:
        """Leave out the units that Juju no longer lists during this hook.

        Juju removes the remote unit from the relation's members before it runs
        relation-departed, and departs every remaining unit before it runs
        relation-broken. The departing unit's data is still readable.
        """
        event = self._event
        if event._relation is None or event._relation.id != relation.id:
            return units
        if event.name.endswith('_relation_broken'):
            return ()
        if event.name.endswith('_relation_departed'):
            departed = self._juju_context.remote_unit_name
            return tuple(unit for unit in units if unit != departed)
        return units

    def config_get(self) -> dict[str, str | int | float | bool]:
        state_config = dict(self._state.config)  # dedup or we'll mutate the state!

        # add defaults
        charm_config = self._charm_spec.config
        if not charm_config:
            return state_config

        for key, value in charm_config['options'].items():
            # if it has a default, and it's not overwritten from State, use it:
            if key not in state_config:
                default_value = value.get('default', _NOT_GIVEN)
                if default_value is not _NOT_GIVEN:  # accept False as default value
                    state_config[key] = default_value

        return state_config  # full config

    @_hook_command('network-get', 'binding_name', 'relation_id')
    def network_get(self, binding_name: str, relation_id: int | None = None):
        # validation:
        extra_bindings = self._charm_spec.meta.get('extra-bindings', ())
        # Juju binds every relation endpoint, including container-scoped ones.
        relation_endpoints = {name for name, _ in self._charm_spec.get_all_relations()}

        # - is binding_name a valid binding name?
        if binding_name in extra_bindings:
            logger.warning('extra-bindings is a deprecated feature')  # fyi

            # - verify that if the binding is an extra binding, we're not ignoring a relation_id
            if relation_id is not None:
                # this should not happen
                logger.error(
                    'cannot pass relation_id to network_get if the binding name is '
                    'that of an extra-binding. Extra-bindings are not mapped to relation IDs.',
                )
        elif binding_name == 'juju-info':
            # implicit relation that always exists
            pass
        # - verify that the binding is a relation endpoint name
        elif binding_name not in relation_endpoints:
            logger.error(
                f'cannot get network binding for {binding_name}: is not a valid relation '
                f'endpoint name nor an extra-binding.',
            )
            raise RelationNotFoundError()

        # Use the same network as the Juju-managed keys in the relation data, so they agree.
        network = _juju_unit_settings.local_unit_network(self._state, binding_name)
        return network._hook_tool_output_fmt()

    # setter methods: these can mutate the state.
    def application_version_set(self, version: str):
        if workload_version := self._state.workload_version:
            # do not record if empty = unset
            self._context.workload_version_history.append(workload_version)

        self._state._update_workload_version(version)

    @_hook_command('status-set', 'status', 'message', app='is_app')
    def status_set(
        self,
        status: _SettableStatusName,
        message: str = '',
        *,
        is_app: bool = False,
    ):
        valid_names = get_args(_SettableStatusName)
        if status not in valid_names:
            raise ModelError(
                f'ERROR invalid status "{status}", expected one of [{", ".join(valid_names)}]',
            )
        self._context._record_status(self._state, is_app)
        status_obj = _EntityStatus.from_status_name(status, message)
        self._state._update_status(status_obj, is_app)

    def juju_log(self, level: str, message: str):
        self._context.juju_log.append(JujuLogLine(level, message))

    @_hook_command('relation-set', 'relation_id', endpoint='relation_name', app='is_app')
    def relation_set(
        self,
        relation_id: int,
        data: Mapping[str, str],
        is_app: bool,
        *,
        relation_name: str | None = None,
    ) -> None:
        self._check_app_data_access(is_app)
        relation = self._get_relation_by_id(relation_id, relation_name)
        if is_app:
            if not self._state.leader:
                # will in practice not be reached because RelationData will check leadership
                # and raise RelationDataAccessError upstream on this path
                raise RuntimeError('needs leadership to set app data')
            tgt = cast('dict[str, str]', relation.local_app_data)
        else:
            tgt = cast('dict[str, str]', relation.local_unit_data)
        juju_version = JujuVersion(self._context.juju_version)
        for key, value in data.items():
            if not is_app and not _juju_unit_settings.charm_can_write(key, juju_version):
                # Juju drops the charm's change to this key when it commits the
                # hook. The charm still sees its own value for the rest of the
                # hook, because ops has already updated its cache.
                logger.warning(
                    'Juju %s ignores changes to %r in the unit databag, so this '
                    'change is not recorded in the output state.',
                    juju_version,
                    key,
                )
                continue
            if value == '':
                # Match the behavior of Juju, which is that setting the value to an
                # empty string will remove the key entirely from the relation data.
                tgt.pop(key, None)
            else:
                tgt[key] = value

    def secret_add(
        self,
        content: dict[str, str],
        *,
        label: str | None = None,
        description: str | None = None,
        expire: datetime.datetime | None = None,
        rotate: SecretRotate | None = None,
        owner: Literal['unit', 'application'] | None = None,
    ) -> str:
        self._check_secrets_available('secret-add')
        from .state import Secret

        secret = Secret(
            content,
            label=label,
            description=description,
            expire=expire,
            rotate=rotate,
            # It's called 'application' in Ops, but 'app' in Scenario.
            owner='app' if owner == 'application' else owner,
        )
        secrets = set(self._state.secrets)
        secrets.add(secret)
        self._state._update_secrets(frozenset(secrets))
        return secret.id

    def _check_can_manage_secret(
        self,
        secret: Secret,
    ):
        if secret.owner is None:
            # The secret is in State.secrets (otherwise _get_secret would have
            # raised already), so the charm has read access; it just doesn't
            # own the secret and so cannot manage it. Set `Secret.owner` to
            # 'unit' or 'app' in the test setup if the charm is meant to own it.
            raise SecretNotFoundError(
                f'You must own secret {secret.id!r} to perform this operation',
            )
        if secret.owner == 'app' and not self.is_leader():
            understandable_error = SecretNotFoundError(
                f'App-owned secret {secret.id!r} can only be managed by the leader.',
            )
            # charm-facing side: respect ops error
            raise ModelError('ERROR permission denied') from understandable_error

    @_hook_command('secret-get', 'id', 'label', 'refresh', 'peek')
    def secret_get(
        self,
        *,
        id: str | None = None,
        label: str | None = None,
        refresh: bool = False,
        peek: bool = False,
    ) -> dict[str, str]:
        self._check_secrets_available('secret-get')
        secret = self._get_secret(id, label)
        # If both the id and label are provided, then update the label.
        if id is not None and label is not None:
            secret._set_label(label)
        juju_version = JujuVersion(self._context.juju_version)
        # In this medieval Juju chapter,
        # secret owners always used to track the latest revision.
        # ref: https://bugs.launchpad.net/juju/+bug/2037120
        if not (juju_version == '3.1.7' or juju_version >= '3.3.1') and secret.owner is not None:
            refresh = True

        if peek or refresh:
            if refresh:
                secret._track_latest_revision()
            assert secret.latest_content is not None
            return dict(secret.latest_content)

        return dict(secret.tracked_content)

    def secret_info_get(
        self,
        *,
        id: str | None = None,
        label: str | None = None,
    ) -> SecretInfo:
        try:
            self._check_secrets_available('secret-info-get')
            secret = self._get_secret(id, label)
            # If both the id and label are provided, then update the label.
            if id is not None and label is not None:
                secret._set_label(label)

            # only "manage"=write access level can read secret info
            self._check_can_manage_secret(secret)
        except ModelError as e:
            # Under Juju, ops runs secret-info-get with only the ID, or only the
            # label if there's no ID, so the note does the same.
            trace = {'id': id} if id is not None else {'label': label}
            self._add_hook_command_note(e, 'secret-info-get', trace)
            raise

        return SecretInfo(
            id=secret.id,
            label=secret.label,
            description=secret.description,
            revision=secret._latest_revision,
            expires=secret.expire,
            rotation=secret.rotate,
            rotates=None,  # not implemented yet.
            model_uuid=self._state.model.uuid,
        )

    @_hook_command('secret-set', 'id', 'label', 'description', 'expire', 'rotate')
    def secret_set(
        self,
        id: str,
        *,
        content: dict[str, str] | None = None,
        label: str | None = None,
        description: str | None = None,
        expire: datetime.datetime | None = None,
        rotate: SecretRotate | None = None,
    ):
        self._check_secrets_available('secret-set')
        secret = self._get_secret(id, label)
        self._check_can_manage_secret(secret)

        new_revision = content is not None
        if new_revision and content == secret.latest_content:
            # In Juju 3.6 and higher, this is a no-op, but it's good to warn
            # charmers if they are doing this, because it's not generally good
            # practice.
            # https://bugs.launchpad.net/juju/+bug/2069238
            logger.warning(
                f'secret {id} contents set to the existing value: new revision not needed',
            )
            new_revision = JujuVersion(self._context.juju_version) < '3.6'

        secret._update_metadata(
            content=content,
            label=label,
            description=description,
            expire=expire,
            rotate=rotate,
            new_revision=new_revision,
        )

    @_hook_command('secret-grant', 'id', 'relation_id', 'unit')
    def secret_grant(self, id: str, relation_id: int, *, unit: str | None = None):
        self._check_secrets_available('secret-grant')
        # Juju checks the relation, and that the unit is in the remote
        # application, before it looks at the secret.
        remote_app = self.relation_remote_app_name(relation_id, _raise_on_error=True)
        assert remote_app is not None  # guaranteed by _raise_on_error=True
        if unit is not None and unit.split('/')[0] != remote_app:
            raise ModelError(
                f'ERROR cannot specify unit "{unit}" in relation to application "{remote_app}"\n'
            )
        secret = self._get_secret(id)
        if secret.owner == 'app' and not self.is_leader():
            # Juju only looks in the secrets that the unit can manage, so to a
            # follower the application's secrets are not found.
            raise SecretNotFoundError(
                f'App-owned secret {secret.id!r} can only be granted by the leader.',
            )
        self._check_can_manage_secret(secret)

        grantee = unit or remote_app
        grants = cast('dict[int, frozenset[str]]', secret.remote_grants)
        grants[relation_id] = grants.get(relation_id, frozenset()).union({grantee})

    @_hook_command('secret-revoke', 'id', 'relation_id', 'unit')
    def secret_revoke(self, id: str, relation_id: int, *, unit: str | None = None):
        self._check_secrets_available('secret-revoke')
        # Juju checks the relation before it looks at the secret.
        remote_app = self.relation_remote_app_name(relation_id, _raise_on_error=True)
        assert remote_app is not None  # guaranteed by _raise_on_error=True
        # Juju accepts revoking a secret that the unit can't manage, and fails
        # the hook when it commits the changes. Raising here instead is
        # deliberate, so that the test fails where the hook would. (For a secret
        # that doesn't exist, Juju 3.6 also fails the hook, and Juju 4.0 doesn't.)
        secret = self._get_secret(id)
        self._check_can_manage_secret(secret)

        grantee = unit or remote_app
        grants = cast('dict[int, frozenset[str]]', secret.remote_grants)
        # Juju accepts revoking a grant that was never made.
        if relation_id not in grants:
            return
        grants[relation_id] -= {grantee}
        if not grants[relation_id]:
            del grants[relation_id]

    @_hook_command('secret-remove', 'id', 'revision')
    def secret_remove(self, id: str, *, revision: int | None = None):
        self._check_secrets_available('secret-remove')
        secret = self._get_secret(id)
        self._check_can_manage_secret(secret)

        # Removing all revisions means that the secret is removed, so is no
        # longer in the state.
        if revision is None:
            secrets = set(self._state.secrets)
            secrets.remove(secret)
            self._state._update_secrets(frozenset(secrets))
            return

        # Juju does not prevent removing the tracked or latest revision, but it
        # is always a mistake to do this. Rather than having the state model a
        # secret where the tracked/latest revision cannot be retrieved but the
        # secret still exists, we raise instead, so that charms know that there
        # is a problem with their code.
        if revision in (secret._tracked_revision, secret._latest_revision):
            raise ValueError(
                'Charms should not remove the latest revision of a secret. '
                'Add a new revision with `set_content()` instead, and the previous '
                'revision will be cleaned up by the secret owner when no longer in use.',
            )

        # For all other revisions, the content is not visible to the charm
        # (this is as designed: the secret is being removed, so it should no
        # longer be in use). That means that the state does not need to be
        # modified - however, unit tests should be able to verify that the remove call was
        # executed, so we track that in a history list in the context.
        self._context.removed_secret_revisions.append(revision)

    def relation_remote_app_name(
        self,
        relation_id: int,
        *,
        relation_name: str | None = None,
        _raise_on_error: bool = False,
    ) -> str | None:
        # ops catches RelationNotFoundErrors and returns None:
        try:
            relation = self._get_relation_by_id(relation_id, relation_name)
        except RelationNotFoundError:
            if _raise_on_error:
                raise
            return None

        if isinstance(relation, PeerRelation):
            return self.app_name
        if isinstance(relation, (Relation, SubordinateRelation)):
            return relation.remote_app_name
        raise TypeError('relation_remote_app_name: unknown relation type')

    def action_set(self, results: dict[str, Any]):
        if not self._event._action:
            raise ActionMissingFromContextError(
                'not in the context of an action event: cannot action-set',
            )
        # let ops validate the results dict
        flat_results = _format_action_result_dict(results)
        # Juju's action-set also rejects these names as any part of a key. ops
        # leaves that to Juju, so the charm gets Juju's error.
        for key in flat_results:
            for part in key.split('.'):
                if part in _RESERVED_ACTION_RESULT_KEYS:
                    raise ModelError(f'ERROR cannot set reserved action key "{part}"')
        # but then we will store it in its unformatted,
        # original form for testing ease
        if self._context.action_results:
            self._context.action_results.update(_copy_results(results))
        else:
            # Store a copy so that later changes to the charm's dict do not
            # leak into the recorded results.
            self._context.action_results = _copy_results(results)

    def action_fail(self, message: str = ''):
        if not self._event._action:
            raise ActionMissingFromContextError(
                'not in the context of an action event: cannot action-fail',
            )
        self._context._action_failure_message = message

    def action_log(self, message: str):
        if not self._event._action:
            raise ActionMissingFromContextError(
                'not in the context of an action event: cannot action-log',
            )
        self._context.action_logs.append(message)

    def action_get(self):
        action = self._event._action
        if not action:
            raise ActionMissingFromContextError(
                'not in the context of an action event: cannot action-get',
            )
        params = copy.deepcopy(dict(action.params))
        action_spec: dict[str, Any] = (self._charm_spec.actions or {}).get(action.name) or {}
        _insert_defaults(params, action_spec.get('params', {}))
        return params

    @_hook_command('storage-add', 'name', 'count')
    def storage_add(self, name: str, count: int = 1):
        if not isinstance(count, int) or isinstance(count, bool):
            raise TypeError(
                f'storage count must be integer, got: {count} ({type(count)})',
            )

        if '/' in name:
            # this error is raised by Harness but not by ops at runtime
            raise ModelError('storage name cannot contain "/"')

        self._context.requested_storages[name] = count

    def storage_list(self, name: str) -> list[int]:
        return [storage.index for storage in self._state.storages if storage.name == name]

    def _storage_event_details(self) -> tuple[int, str]:
        storage = self._event._storage
        if not storage:
            # only occurs if this method is called when outside the scope of a storage event
            raise RuntimeError('unable to find storage key in ""')
        fs_path = storage.get_filesystem(self._context)
        return storage.index, str(fs_path)

    def storage_get(self, storage_name_id: str, attribute: str) -> str:
        if not len(attribute) > 0:  # assume it's an empty string.
            raise RuntimeError(
                'calling storage_get with `attribute=""` will return a dict '
                'and not a string. This usage is not supported.',
            )

        if attribute != 'location':
            # this should not happen: in ops it's hardcoded to be "location"
            raise NotImplementedError(
                f'storage-get not implemented for attribute={attribute}',
            )

        name, index = storage_name_id.split('/')
        index = int(index)
        storages: list[Storage] = [
            s for s in self._state.storages if s.name == name and s.index == index
        ]

        # should not really happen: sanity checks. In practice, ops will guard against these paths.
        if not storages:
            raise RuntimeError(f'Storage with name={name} and index={index} not found.')
        if len(storages) > 1:
            raise RuntimeError(
                f'Multiple Storage instances with name={name} and index={index} found. '
                f'Inconsistent state.',
            )

        storage = storages[0]
        fs_path = storage.get_filesystem(self._context)
        return str(fs_path)

    def planned_units(self) -> int:
        return self._state.planned_units

    # legacy ops API that we don't intend to mock:
    def pod_spec_set(
        self,
        spec: Mapping[str, Any],
        k8s_resources: Mapping[str, Any] | None = None,
    ) -> NoReturn:
        raise NotImplementedError(
            'pod-spec-set is not implemented in Scenario (and probably never will be: '
            "it's deprecated API)",
        )

    def add_metrics(
        self,
        metrics: Mapping[str, int | float],
        labels: Mapping[str, str] | None = None,
    ) -> NoReturn:
        raise NotImplementedError(
            'add-metrics is not implemented in Scenario '
            '(and never will be: it was removed in Juju 3.6.11)'
        )

    @_hook_command('resource-get', 'resource_name')
    def resource_get(self, resource_name: str) -> str:
        # We assume that there are few enough resources that a linear search
        # will perform well enough.
        for resource in self._state.resources:
            if resource.name == resource_name:
                return str(resource.path)
        # Ops raises NameError before getting here if the resource isn't in the
        # metadata. A declared resource with nothing attached is valid in Juju,
        # for example a local deploy without --resource, and resource-get fails.
        # The message matches Juju's, apart from the controller address.
        unit_tag = 'unit-' + self.unit_name.replace('/', '-')
        url = f'https://.../model/{self._state.model.uuid}/units/{unit_tag}/resources/{resource_name}'
        raise ModelError(
            f'ERROR could not download resource: HTTP request failed: '
            f'Get {url}: resource#{self.app_name}/{resource_name} not found'
        )

    @_hook_command('credential-get')
    def credential_get(self) -> CloudSpec_Ops:
        if not self._context.app_trusted:
            raise ModelError(
                'ERROR charm is not trusted, initialise Context with `app_trusted=True`',
            )
        if not self._state.model.cloud_spec:
            raise ModelError(
                'ERROR cloud spec is empty, initialise it with '
                '`State(model=Model(..., cloud_spec=ops.CloudSpec(...)))`',
            )
        return self._state.model.cloud_spec._to_ops()


class _MockPebbleClient(_TestingPebbleClient):
    def __init__(
        self,
        socket_path: str,
        container_root: Path,
        mounts: Mapping[str, Mount],
        *,
        state: State,
        event: Event,
        charm_spec: _CharmSpec[CharmType],
        context: Context[CharmType],
        container_name: str,
    ):
        self._state = state
        self.socket_path = socket_path
        self._event = event
        self._charm_spec = charm_spec
        self._context = context
        self._container_name = container_name

        # wipe just in case
        if container_root.exists():
            if any(container_root.iterdir()):
                logger.warning(
                    'Container %r has a non-empty filesystem that will be wiped before this run.'
                    ' If you are trying to mock filesystem contents, use Mounts instead.'
                    ' If you are reusing a Context instance across multiple ctx.run() calls,'
                    ' note that the filesystem is cleared between runs.',
                    container_name,
                )
            # Path.rmdir will fail if root is nonempty
            shutil.rmtree(container_root)

        # initialize simulated filesystem
        container_root.mkdir(parents=True)
        for mount in mounts.values():
            path = Path(mount.location).parts
            mounting_dir = container_root.joinpath(*path[1:])
            mounting_dir.parent.mkdir(parents=True, exist_ok=True)
            mounting_dir.symlink_to(Path(mount.source).absolute())

        self._root = container_root

        self._changes: dict[str, pebble.Change] = {}
        # The service and on-failure action that shut Pebble down, if any.
        self._shutdown_cause: str | None = None

        # load any existing notices and check information from the state
        self._notices: dict[tuple[str, str], pebble.Notice] = {}
        self._last_notice_id = 0
        self._check_infos: dict[str, pebble.CheckInfo] = {}
        try:
            container = state.get_container(self._container_name)
        except KeyError:
            # The container is in the metadata but not in the state - perhaps
            # this is an install event, at which point the container doesn't
            # exist yet. This means there will be no notices or check infos.
            pass
        else:
            for notice in container.notices:
                if hasattr(notice.type, 'value'):
                    notice_type = cast('pebble.NoticeType', notice.type).value
                else:
                    notice_type = str(notice.type)
                self._notices[notice_type, notice.key] = notice._to_ops()
                # New notices get the next numeric ID, as in Pebble. A test can
                # give a notice any string ID, but a non-numeric one can't clash
                # with a generated ID.
                if notice.id.isdigit():
                    self._last_notice_id = max(self._last_notice_id, int(notice.id))
            now = datetime.datetime.now()
            for check in container.check_infos:
                self._check_infos[check.name] = check._to_ops()
                kind = (
                    pebble.ChangeKind.PERFORM_CHECK.value
                    if check.status == pebble.CheckStatus.UP
                    else pebble.ChangeKind.RECOVER_CHECK.value
                )
                change = pebble.Change(
                    pebble.ChangeID(str(uuid.uuid4())),
                    kind,
                    summary=check.name,
                    status=pebble.ChangeStatus.DOING.value,
                    tasks=[],
                    ready=False,
                    err=None,
                    spawn_time=now,
                    ready_time=now,
                )
                assert check.change_id is not None
                self._changes[check.change_id] = change

    def get_plan(self) -> pebble.Plan:
        self._check_connection()
        return self._container.plan

    def _notify(
        self,
        type: pebble.NoticeType,
        key: str,
        *,
        data: dict[str, str] | None = None,
        repeat_after: datetime.timedelta | None = None,
    ) -> tuple[str, bool]:
        result = super()._notify(type, key, data=data, repeat_after=repeat_after)
        self._update_state_notices()
        return result

    def _update_state_notices(self):
        """Copy any new or changed notices into the state."""
        notices = [
            Notice(
                key=notice.key,
                id=notice.id,
                user_id=notice.user_id,
                type=notice.type,
                first_occurred=notice.first_occurred,
                last_occurred=notice.last_occurred,
                last_repeated=notice.last_repeated,
                occurrences=notice.occurrences,
                last_data=notice.last_data,
                repeat_after=notice.repeat_after,
                expire_after=notice.expire_after,
            )
            for notice in self._notices.values()
        ]
        object.__setattr__(self._container, 'notices', notices)

    def _update_state_check_infos(self):
        """Copy any new or changed check infos into the state."""
        infos: set[CheckInfo] = set()
        for info in self._check_infos.values():
            if isinstance(info.status, str):
                status = pebble.CheckStatus(info.status)
            else:
                status = info.status
            check_info = CheckInfo(
                name=info.name,
                level=info.level,
                startup=info.startup,
                status=status,
                successes=info.successes,
                failures=info.failures,
                threshold=info.threshold,
                change_id=info.change_id,
            )
            infos.add(check_info)
        object.__setattr__(self._container, 'check_infos', frozenset(infos))

    def _emit_service_notices(self, services: Iterable[str]) -> None:
        """Record the notices declared for each service that just started."""
        emitted = False
        # Pebble starts a service once, however many times it's named.
        for name in dict.fromkeys(services):
            behaviour = self._find_service_behaviour(name)
            if behaviour is None or behaviour.start is ServiceStart.FAILS:
                # A service that never started can't have notified anything.
                continue
            for notice in behaviour.emits:
                notice_type = (
                    notice.type
                    if isinstance(notice.type, pebble.NoticeType)
                    else pebble.NoticeType(notice.type)
                )
                self._notify(notice_type, notice.key, data=dict(notice.last_data))
                emitted = True
        if emitted:
            self._update_state_notices()

    def replan_services(self, timeout: float = 30.0, delay: float = 0.1):
        # Harness sets up the checks before it checks the connection, so check it
        # first to leave the state alone when Pebble can't be reached.
        self._check_connection()
        enabled = self._enabled_service_names()
        if not self._has_failing_behaviour(self._not_running(enabled)):
            try:
                super().replan_services(timeout=timeout, delay=delay)
            finally:
                self._update_state_check_infos()
            # Harness's replan ends in autostart_services, which has already
            # applied the exits and emitted the notices of the services it started.
            return
        # Pebble sets up the checks before it starts the services, and keeps
        # them when a declared failure makes the replan fail.
        try:
            self._replan_checks()
            self._start_with_behaviours('replan', enabled, skip_running=True)
        finally:
            self._update_state_check_infos()

    def start_services(
        self,
        services: list[str],
        timeout: float = 30.0,
        delay: float = 0.1,
    ) -> pebble.ChangeID:
        if isinstance(services, str):
            raise TypeError(f'start_services should take a list of names, not just "{services}"')
        not_running = self._not_running(services)
        if self._has_failing_behaviour(not_running):
            return self._start_with_behaviours('start', services, skip_running=True)
        change_id = super().start_services(services, timeout=timeout, delay=delay)
        # Pebble leaves a running service alone, so only the others can exit
        # or notify.
        self._apply_exit_behaviours(not_running)
        self._emit_service_notices(not_running)
        self._shut_down_after_exits(not_running)
        return change_id

    def restart_services(
        self,
        services: list[str],
        timeout: float = 30.0,
        delay: float = 0.1,
    ) -> pebble.ChangeID:
        if isinstance(services, str):
            raise TypeError(f'restart_services should take a list of names, not just "{services}"')
        if self._has_failing_behaviour(services):
            return self._start_with_behaviours('restart', services)
        change_id = super().restart_services(services, timeout=timeout, delay=delay)
        self._apply_exit_behaviours(services)
        self._emit_service_notices(services)
        self._shut_down_after_exits(services)
        return change_id

    def autostart_services(self, timeout: float = 30.0, delay: float = 0.1):
        enabled = self._enabled_service_names()
        not_running = self._not_running(enabled)
        if self._has_failing_behaviour(not_running):
            return self._start_with_behaviours('autostart', enabled, skip_running=True)
        change_id = super().autostart_services(timeout=timeout, delay=delay)
        # Pebble leaves a running service alone, so only the others can exit
        # or notify.
        self._apply_exit_behaviours(not_running)
        self._emit_service_notices(not_running)
        self._shut_down_after_exits(not_running)
        return change_id

    def _enabled_service_names(self) -> list[str]:
        # The services that ``autostart``/``replan`` will try to start.
        return [
            name
            for name, service in self._render_services().items()
            if service.startup == pebble.ServiceStartup.ENABLED.value
        ]

    def _find_service_behaviour(self, service_name: str) -> ServiceBehaviour | None:
        for behaviour in self._container.service_behaviours:
            if behaviour.service_name == service_name:
                return behaviour
        return None

    def _not_running(self, services: list[str]) -> list[str]:
        # Pebble does nothing when asked to start a service that's already
        # running, so a declared failure only applies to the others.
        return [
            name for name in services if self._service_status.get(name) not in _ACTIVE_STATUSES
        ]

    def _has_failing_behaviour(self, services: list[str]) -> bool:
        for name in services:
            behaviour = self._find_service_behaviour(name)
            if behaviour is not None and behaviour.start is ServiceStart.FAILS:
                return True
        return False

    def _apply_exit_behaviours(self, services: list[str]) -> None:
        """Set the status of each requested ``EXITS`` service to its post-exit value.

        Only called after a start/restart/replan/autostart call has succeeded
        and set every requested service ``ACTIVE``. An ``EXITS`` service's
        call succeeds (unlike ``FAILS``), but the service doesn't stay up.
        """
        known_services = self._render_services()
        for name in services:
            behaviour = self._find_service_behaviour(name)
            if behaviour is None or behaviour.start is not ServiceStart.EXITS:
                continue
            self._service_status[name] = self._service_exit_detail(known_services[name], behaviour)

    def _shut_down_after_exits(self, services: list[str]) -> None:
        """Shut Pebble down if a requested ``EXITS`` service's exit action says to.

        Called last, after the call has succeeded: the start itself isn't
        affected, only what comes after.
        """
        known_services = self._render_services()
        for name in services:
            behaviour = self._find_service_behaviour(name)
            if behaviour is None or behaviour.start is not ServiceStart.EXITS:
                continue
            if self._triggers_shutdown(known_services[name], behaviour):
                self._shut_down(self._describe_shutdown(name, known_services[name], behaviour))
                return

    def _start_with_behaviours(
        self,
        kind: Literal['start', 'restart', 'autostart', 'replan'],
        services: list[str],
        *,
        skip_running: bool = False,
    ) -> NoReturn:
        """Apply declared ``ServiceBehaviour``s to a request that starts services.

        Only called when at least one requested service is declared
        ``ServiceStart.FAILS``, so this always raises ``pebble.ChangeError``,
        matching what real Pebble raises. Services with no declared FAILS
        behaviour still reach a status before the error is raised (ACTIVE,
        or an ``EXITS`` service's post-exit status), because Pebble tracks
        each service's start attempt independently. This doesn't follow
        ``requires`` yet: Pebble holds a service that requires a failing one,
        but here it reaches ACTIVE too, and a required service's ``on-failure``
        shutdown doesn't happen. It also doesn't follow ``after`` or
        ``before``: the tasks are in name order, where Pebble would start a
        service after the ones it's declared to come after.

        ``kind`` is the change kind Pebble uses for whichever entry point got
        us here (``start``/``restart``/``autostart``/``replan``), and the
        change summary's verb follows it.

        With ``skip_running``, services that are already running are left
        alone, as Pebble does for a start, autostart or replan.

        If a failing service's ``on-failure`` action, or an ``EXITS``
        service's exit action, is a shutdown, Pebble shuts itself down after
        the change: the charm still gets the ``ChangeError``, and then the
        container is unreachable.
        """
        self._check_connection()
        known_services = self._render_services()
        for name in services:
            if name not in known_services:
                raise self._api_error(
                    400, f'cannot {kind} services: service {name} does not exist'
                )
        # Pebble starts a service once, however many times it's named.
        services = list(dict.fromkeys(services))

        # A running service still gets a start task and counts in the summary,
        # but Pebble leaves it running rather than failing it.
        running: set[str] = set()
        if skip_running:
            running = set(services) - set(self._not_running(services))
        # Pebble orders by after/before and groups services by requires, and
        # uses name order otherwise. Only the name order is modelled here.
        ordered = sorted(services)

        failing: list[tuple[str, ServiceBehaviour]] = []
        shutdown_cause: str | None = None
        for name in ordered:
            if name in running:
                continue
            behaviour = self._find_service_behaviour(name)
            if behaviour is not None and behaviour.start is ServiceStart.FAILS:
                failing.append((name, behaviour))
            elif behaviour is not None and behaviour.start is ServiceStart.EXITS:
                # An EXITS service started alongside a FAILS one still comes
                # up and then exits, because Pebble tracks each service's start
                # attempt independently.
                self._service_status[name] = self._service_exit_detail(
                    known_services[name], behaviour
                )
                if shutdown_cause is None and self._triggers_shutdown(
                    known_services[name], behaviour
                ):
                    shutdown_cause = self._describe_shutdown(name, known_services[name], behaviour)
            else:
                self._service_status[name] = pebble.ServiceStatus.ACTIVE

        # The services that did start have notified, even though the call as a
        # whole is about to fail: Pebble tracks each service independently.
        failed = {name for name, _ in failing}
        self._emit_service_notices(
            name for name in ordered if name not in failed and name not in running
        )

        tasks: list[pebble.Task] = []
        bullets: list[str] = []
        spawn_time = datetime.datetime.now(tz=datetime.timezone.utc)
        ready_time = spawn_time + datetime.timedelta(milliseconds=10)

        def _task(
            name: str, task_kind: str, status: str, log: list[str] | None = None
        ) -> pebble.Task:
            verb = task_kind.capitalize()
            return pebble.Task(
                id=pebble.TaskID(str(uuid.uuid4())),
                kind=task_kind,
                summary=f'{verb} service "{name}"',
                status=status,
                log=log or [],
                progress=pebble.TaskProgress(label='', done=1, total=1),
                spawn_time=spawn_time,
                ready_time=ready_time,
            )

        failing_by_name = dict(failing)

        # A restart change carries every "stop" task before any "start" task
        # -- real Pebble builds the two task sets independently (a StopOrder
        # pass, then a StartOrder pass) and concatenates them, rather than
        # interleaving stop/start per service.
        if kind == 'restart':
            for name in ordered:
                tasks.append(_task(name, 'stop', 'Done'))

        for name in ordered:
            behaviour = failing_by_name.get(name)
            if behaviour is None:
                # Pebble emits a Done task for services that did start, not
                # only for the failures. For one that was already running, it
                # also logs that on the task.
                log = None
                if name in running:
                    log = [f'{_rfc3339_now()} INFO Service "{name}" already started.']
                tasks.append(_task(name, 'start', 'Done', log))
                continue
            reason, status, log = self._service_failure_detail(known_services[name], behaviour)
            self._service_status[name] = status
            if shutdown_cause is None and self._triggers_shutdown(known_services[name], behaviour):
                shutdown_cause = self._describe_shutdown(name, known_services[name], behaviour)
            bullets.append(f'- Start service "{name}" ({reason})')
            tasks.append(_task(name, 'start', 'Error', log))

        err = 'cannot perform the following tasks:\n' + '\n'.join(bullets)
        # Pebble's summary leads with the first requested name for start and
        # restart, and with the first in start order for autostart and replan.
        leading = services[0] if kind in ('start', 'restart') else ordered[0]
        summary = f'{kind.capitalize()} service "{leading}"'
        if len(ordered) > 1:
            summary += f' and {len(ordered) - 1} more'
        change = pebble.Change(
            id=pebble.ChangeID(str(uuid.uuid4())),
            kind=kind,
            summary=summary,
            status='Error',
            tasks=tasks,
            ready=True,
            err=err,
            spawn_time=spawn_time,
            ready_time=ready_time,
        )
        self._changes[change.id] = change
        if shutdown_cause is not None:
            # The charm still gets the error for the start, and then finds
            # Pebble gone on its next call.
            self._shut_down(shutdown_cause)
        raise pebble.ChangeError(err, change)

    def _service_failure_detail(
        self,
        service: pebble.Service,
        behaviour: ServiceBehaviour,
    ) -> tuple[str, pebble.ServiceStatus | str, list[str]]:
        """Return (reason, status, task.log) for a FAILS service."""
        if behaviour.failure_mode is ServiceFailureMode.EXEC_ERROR:
            # Pebble splits the command with shell rules, and Go only looks a
            # name without a slash up on the PATH, with a different error. Pebble
            # rejects a plan with no command, but nothing here does, so use the
            # service name when there isn't one.
            command = (shlex.split(service.command) or [service.name])[0]
            if '/' in command:
                reason = f'cannot start service: fork/exec {command}: no such file or directory'
            else:
                reason = (
                    f'cannot start service: exec: "{command}": executable file not found in $PATH'
                )
            log = [f'{_rfc3339_now()} ERROR {reason}']
            return reason, pebble.ServiceStatus.INACTIVE, log

        verb = self._exit_verb(service, behaviour.exit_code)
        reason = (
            f'service start attempt: exited quickly with code {behaviour.exit_code}, will {verb}'
        )
        status = self._exit_status(verb, behaviour.exit_code)
        # Pebble only adds the service's recent output when there is some, and
        # a declared failure has none.
        log = [f'{_rfc3339_now()} ERROR {reason}']
        return reason, status, log

    @staticmethod
    def _on_failure_verb(on_failure: str) -> str:
        if on_failure in ('', 'restart'):
            return 'restart'
        if on_failure in ('ignore', 'shutdown', 'success-shutdown'):
            return on_failure
        # Pebble rejects any other on-failure action when it loads the layer.
        raise ValueError(
            f'on-failure: {on_failure!r} is not a valid Pebble on-failure action; '
            "Pebble accepts '' (its default, equivalent to 'restart'), 'restart', "
            "'ignore', 'shutdown' and 'success-shutdown'."
        )

    def _service_exit_detail(
        self,
        service: pebble.Service,
        behaviour: ServiceBehaviour,
    ) -> pebble.ServiceStatus | str:
        """Return the resulting status for an ``EXITS`` service.

        The call that started the service has already succeeded, so there's
        no reason, log or ``ChangeError`` to build here, only the status.
        """
        return self._exit_status(
            self._exit_verb(service, behaviour.exit_code), behaviour.exit_code
        )

    @staticmethod
    def _exit_policy(service: pebble.Service, exit_code: int) -> tuple[str, str]:
        """Return the policy Pebble applies to an exit with ``exit_code``, and its action."""
        if exit_code == 0:
            return 'on-success', service.on_success
        return 'on-failure', service.on_failure

    def _exit_verb(self, service: pebble.Service, exit_code: int) -> str:
        if exit_code == 0:
            return self._on_success_verb(service.on_success)
        return self._on_failure_verb(service.on_failure)

    @staticmethod
    def _exit_status(verb: str, exit_code: int) -> pebble.ServiceStatus | str:
        if verb == 'restart':
            return 'backoff'
        if verb == 'ignore' and exit_code == 0:
            return pebble.ServiceStatus.INACTIVE
        # Pebble leaves the service exited (ERROR) after a nonzero exit with
        # ignore, and after any exit whose action is a shutdown.
        return pebble.ServiceStatus.ERROR

    @staticmethod
    def _on_success_verb(on_success: str) -> str:
        if on_success in ('', 'restart'):
            return 'restart'
        if on_success in ('ignore', 'shutdown', 'failure-shutdown'):
            return on_success
        # Pebble rejects any other on-success action when it loads the layer.
        raise ValueError(
            f'on-success: {on_success!r} is not a valid Pebble on-success action; '
            "Pebble accepts '' (its default, equivalent to 'restart'), 'restart', "
            "'ignore', 'shutdown' and 'failure-shutdown'."
        )

    @staticmethod
    def _triggers_shutdown(service: pebble.Service, behaviour: ServiceBehaviour) -> bool:
        """Whether a service's declared exit makes Pebble shut itself down.

        Pebble applies ``on-failure`` to a nonzero exit and ``on-success`` to a
        clean one, both for a service that exits while it is starting
        (``FAILS``) and for one that exits later (``EXITS``). A command that
        can't be exec'd at all never exits, so its policy never applies.
        """
        if behaviour.start is ServiceStart.RUNS:
            return False
        if (
            behaviour.start is ServiceStart.FAILS
            and behaviour.failure_mode is ServiceFailureMode.EXEC_ERROR
        ):
            return False
        _, action = _MockPebbleClient._exit_policy(service, behaviour.exit_code)
        return action in _SHUTDOWN_ACTIONS

    @staticmethod
    def _describe_shutdown(name: str, service: pebble.Service, behaviour: ServiceBehaviour) -> str:
        """Describe the exit that shut Pebble down, for the error that follows."""
        policy, action = _MockPebbleClient._exit_policy(service, behaviour.exit_code)
        what = 'failed to start' if behaviour.start is ServiceStart.FAILS else 'exited'
        return f'service "{name}" {what} ({policy}: {action})'

    def _shut_down(self, cause: str) -> None:
        """Make the container unreachable for the rest of the run.

        When a service's ``on-success`` or ``on-failure`` action is a
        shutdown, Pebble shuts itself down. The charm may get one more call in
        before the daemon is gone; this models the usual outcome, where it
        doesn't: the container gets ``can_connect=False``, so later Pebble
        calls behave as they do for any container that can't connect. Pebble
        stops the running services, and any in backoff, on its way down, so
        they end up inactive. Restarting the container happens between hooks,
        so it isn't modelled.
        """
        for name, status in list(self._service_status.items()):
            if status in _ACTIVE_STATUSES or status == 'backoff':
                self._service_status[name] = pebble.ServiceStatus.INACTIVE
        object.__setattr__(self._container, 'can_connect', False)
        self._shutdown_cause = cause

    def add_layer(
        self,
        label: str,
        layer: str | pebble.LayerDict | pebble.Layer,
        *,
        combine: bool = False,
    ):
        super().add_layer(label, layer, combine=combine)
        self._update_state_check_infos()

    def start_checks(self, names: Iterable[str]) -> list[str]:
        started = super().start_checks(names)
        self._update_state_check_infos()
        return started

    def stop_checks(self, names: Iterable[str]) -> list[str]:
        stopped = super().stop_checks(names)
        self._update_state_check_infos()
        return stopped

    @property
    def _container(self) -> ContainerSpec:
        container_name = self.socket_path.split('/')[-2]
        try:
            return next(
                filter(lambda x: x.name == container_name, self._state.containers),
            )
        except StopIteration:
            raise RuntimeError(
                f'container with name={container_name!r} not found. '
                f'Did you forget a Container, or is the socket path '
                f'{self.socket_path!r} wrong?',
            ) from None

    # These properties override plain-dict attributes on the Harness parent
    # (self._layers / self._service_status) because the scenario mock keeps
    # state on the Container dataclass rather than on the client. Pyright
    # rightly flags overriding a variable with a differently-typed property,
    # but resolving it properly would require reworking the parent class to
    # let subclasses plug in a state source. Don't remove the ignores without
    # that refactor.
    @property
    def _layers(self) -> dict[str, pebble.Layer]:  # pyright: ignore[reportIncompatibleVariableOverride]
        # The runtime value is a dict, but Container.layers is annotated
        # Mapping. Ignored (rather than cast) so pyright alerts us if the
        # source type is ever narrowed to dict and this override is no
        # longer needed.
        return self._container.layers  # pyright: ignore[reportReturnType]

    @property
    def _service_status(self) -> dict[str, pebble.ServiceStatus | str]:  # pyright: ignore[reportIncompatibleVariableOverride]
        # See _layers.
        return self._container.service_statuses  # pyright: ignore[reportReturnType]

    # Based on a method of the same name from Harness.
    def _find_exec_handler(self, command: list[str]) -> Exec | None:
        handlers = {exe.command_prefix: exe for exe in self._container.execs}
        # Start with the full command and, each loop iteration, drop the last
        # element, until it matches one of the command prefixes in the execs.
        # This includes matching against the empty list, which will match any
        # command, if there is not a more specific match.
        for prefix_len in reversed(range(len(command) + 1)):
            command_prefix = tuple(command[:prefix_len])
            if command_prefix in handlers:
                return handlers[command_prefix]
        # None of the command prefixes in the execs matched the command, no
        # matter how much of it was used, so we have failed to find a handler.
        return None

    def exec(
        self,
        command: list[str],
        *,
        environment: dict[str, str] | None = None,
        working_dir: str | None = None,
        timeout: float | None = None,
        user_id: int | None = None,
        user: str | None = None,
        group_id: int | None = None,
        group: str | None = None,
        stdin: str | bytes | TextIO | BinaryIO | None = None,
        stdout: TextIO | BinaryIO | None = None,
        stderr: TextIO | BinaryIO | None = None,
        encoding: str | None = 'utf-8',
        combine_stderr: bool = False,
        **kwargs: Any,
    ):
        # Real Pebble checks these before it sends anything.
        if isinstance(stdin, str) and encoding is None:
            raise ValueError('encoding must be set if stdin is str')
        if isinstance(stdin, bytes) and encoding is not None:
            raise ValueError('encoding must be None if stdin is bytes')

        self._check_connection()
        handler = self._find_exec_handler(command)
        if not handler:
            raise ExecError(
                command,
                127,
                '',
                f'mock for cmd {command} not found. Please patch out whatever '
                f'leads to the call, or pass to the Container {self._container.name} '
                f'a scenario.Exec mock for the command your charm is attempting '
                f'to run, such as '
                f"'Container(..., execs={{scenario.Exec({list(command)}, ...)}})'",
            )

        # Pebble raises an exception from reading stdin or from a writer once the
        # process has finished, not from exec(), so keep the first one and raise
        # it from wait().
        io_error: Exception | None = None
        # With encoding=None, Pebble sends bytes, so encode the mocked output.
        handler_stdout = handler.stdout if encoding is not None else handler.stdout.encode()
        handler_stderr = handler.stderr if encoding is not None else handler.stderr.encode()
        if stdin is None:
            proc_stdin = self._transform_exec_handler_output(b'', encoding)
        else:
            proc_stdin = None
            if isinstance(stdin, str) and encoding is not None:
                # Like the real client, encode str input in exec().
                stdin.encode(encoding)
            elif hasattr(stdin, 'read'):
                try:
                    stdin = stdin.read()  # type: ignore
                except Exception as exc:
                    io_error = exc
                    stdin = None
                if isinstance(stdin, str) and encoding is not None:
                    try:
                        stdin.encode(encoding)
                    except UnicodeEncodeError as exc:
                        io_error = exc
        if stdout is None:
            proc_stdout = self._transform_exec_handler_output(handler_stdout, encoding)
        else:
            proc_stdout = None
            try:
                stdout.write(handler_stdout)  # type: ignore
            except Exception as exc:
                if io_error is None:
                    io_error = exc
        if stderr is None:
            proc_stderr = self._transform_exec_handler_output(handler_stderr, encoding)
        else:
            proc_stderr = None
            try:
                stderr.write(handler_stderr)  # type: ignore
            except Exception as exc:
                if io_error is None:
                    io_error = exc

        args = ExecArgs(
            command=command,
            environment=environment or {},
            working_dir=working_dir,
            timeout=timeout,
            user_id=user_id,
            user=user,
            group_id=group_id,
            group=group,
            stdin=stdin,  # type:ignore  # If None, will be replaced by proc_stdin.read() later.
            encoding=encoding,
            combine_stderr=combine_stderr,
        )
        try:
            self._context.exec_history[self._container_name].append(args)
        except KeyError:
            self._context.exec_history[self._container_name] = [args]

        change_id = handler._run()
        return cast(
            'pebble.ExecProcess[Any]',
            _MockExecProcess(
                change_id=change_id,
                args=args,
                return_code=handler.return_code,
                stdin=proc_stdin,
                stdout=proc_stdout,
                stderr=proc_stderr,
                io_error=io_error,
            ),
        )

    def _check_connection(self):
        if not self._container.can_connect:
            if self._shutdown_cause is not None:
                msg = f'Cannot connect to Pebble: it shut down after {self._shutdown_cause}'
            else:
                msg = (
                    f'Cannot connect to Pebble; did you forget to set '
                    f'can_connect=True for container {self._container.name}?'
                )
            raise pebble.ConnectionError(msg)

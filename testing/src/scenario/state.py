# Copyright 2023 Canonical Ltd.
# See LICENSE file for licensing details.

"""The core State object, and the components inside it."""

from __future__ import annotations

import copy
import dataclasses
import datetime
import inspect
import pathlib
import random
import re
import string
import warnings
from collections.abc import Callable, Iterable, Mapping, Sequence
from enum import Enum
from itertools import chain
from typing import (
    TYPE_CHECKING,
    Any,
    ClassVar,
    Generic,
    Literal,
    NoReturn,
    TypeVar,
    cast,
    final,
    overload,
)
from uuid import uuid4

import yaml

import ops
from ops import CharmBase, CharmEvents, SecretRotate, StatusBase, pebble
from ops import CloudCredential as CloudCredential_Ops
from ops import CloudSpec as CloudSpec_Ops
from ops import ProxyConfig as ProxyConfig_Ops
from ops._private import pebble_layers

from . import _charmcraft_extensions
from .errors import MetadataNotFoundError, StateValidationError
from .logger import logger as scenario_logger

if TYPE_CHECKING:  # pragma: no cover
    from typing import TypedDict

    from typing_extensions import Unpack

    from . import Context

    # Fields that from_context() forwards through **kwargs to State.__init__.
    # These are the State fields that from_context() does not accept as
    # explicit parameters — the explicit ones (config, relations, containers,
    # storages, stored_states) merge with or replace metadata-derived
    # defaults; these have no metadata equivalent and pass straight through.
    class _StateKwargsRest(TypedDict, total=False):
        networks: Iterable[Network]
        opened_ports: Iterable[Port | ops.Port]
        leader: bool
        model: Model
        secrets: Iterable[Secret]
        resources: Iterable[Resource]
        planned_units: int
        deferred: Iterable[DeferredEvent]
        app_status: _EntityStatus
        unit_status: _EntityStatus
        workload_version: str


AnyJson = str | bool | dict[str, 'AnyJson'] | int | float | list['AnyJson']
RawSecretRevisionContents = RawDataBagContents = Mapping[str, str]
UnitID = int

CharmType = TypeVar('CharmType', bound=CharmBase)
# Covariant version used by :class:`_CharmSpec` so that, for example,
# ``_CharmSpec[MyCharm]`` is assignable to ``_CharmSpec[CharmBase]``.
# ``_CharmSpec`` is a frozen dataclass, so covariance is sound here.
_CharmTypeCo = TypeVar('_CharmTypeCo', bound=CharmBase, covariant=True)
_RelationType = TypeVar('_RelationType', bound='RelationBase')

logger = scenario_logger.getChild('state')

ATTACH_ALL_STORAGES = 'ATTACH_ALL_STORAGES'
CREATE_ALL_RELATIONS = 'CREATE_ALL_RELATIONS'
BREAK_ALL_RELATIONS = 'BREAK_ALL_RELATIONS'
DETACH_ALL_STORAGES = 'DETACH_ALL_STORAGES'

_ACTION_EVENT_SUFFIX = '_action'
# all builtin events except secret events. They're special because they carry secret metadata.
_BUILTIN_EVENTS = {
    'start',
    'stop',
    'install',
    'remove',
    'update_status',
    'config_changed',
    'upgrade_charm',
    'pre_series_upgrade',
    'post_series_upgrade',
    'leader_elected',
    'leader_settings_changed',
    'collect_metrics',
}
_FRAMEWORK_EVENTS = {
    'pre_commit',
    'commit',
    'collect_app_status',
    'collect_unit_status',
}
_PEBBLE_READY_EVENT_SUFFIX = '_pebble_ready'
_PEBBLE_CUSTOM_NOTICE_EVENT_SUFFIX = '_pebble_custom_notice'
_PEBBLE_CHECK_FAILED_EVENT_SUFFIX = '_pebble_check_failed'
_PEBBLE_CHECK_RECOVERED_EVENT_SUFFIX = '_pebble_check_recovered'
_RELATION_EVENTS_SUFFIX = {
    '_relation_changed',
    '_relation_broken',
    '_relation_joined',
    '_relation_departed',
    '_relation_created',
}
_STORAGE_EVENTS_SUFFIX = {
    '_storage_detaching',
    '_storage_attached',
}

_SECRET_EVENTS = {
    'secret_changed',
    'secret_remove',
    'secret_rotate',
    'secret_expired',
}


def _list_of_str(value: Iterable[str], name: str) -> list[str]:
    """Convert an iterable of strings to a list, rejecting a bare ``str`` or ``bytes``.

    The type hints say ``Iterable[str]``, but a bare string also satisfies
    that. Iterating a ``str`` character-by-character (or ``bytes`` byte-by-byte)
    is never what the caller intended, so reject both up front.
    """
    if isinstance(value, (str, bytes)):
        raise StateValidationError(
            f'{name} must be an iterable of strings, not a single string; '
            f'did you mean [{value!r}]?',
        )
    return list(value)


# A lot of JujuLogLine objects are created, so we want them to be fast and light.
# Dataclasses define __slots__, so are small, and a namedtuple is actually
# slower to create than a dataclass. A plain dictionary (or TypedDict) would be
# about twice as fast, but less convenient to use.
@dataclasses.dataclass(frozen=True)
class JujuLogLine:
    """An entry in the Juju debug-log."""

    level: str
    """The level of the message, for example ``INFO`` or ``ERROR``."""
    message: str
    """The log message."""


@dataclasses.dataclass(frozen=True, kw_only=True, init=False)
class CloudCredential:  # ruff: ignore[undocumented-public-class]
    __doc__ = ops.CloudCredential.__doc__

    auth_type: str
    """Authentication type."""

    attributes: Mapping[str, str]
    """A dictionary containing cloud credentials.

    For example, for AWS, it contains `access-key` and `secret-key`;
    for Azure, `application-id`, `application-password` and `subscription-id`
    can be found here.
    """

    redacted: Sequence[str]
    """A list of redacted generic cloud API secrets."""

    def __init__(
        self,
        *,
        auth_type: str,
        attributes: Mapping[str, str] = {},
        redacted: Iterable[str] = (),
    ):
        object.__setattr__(self, 'auth_type', auth_type)
        object.__setattr__(self, 'attributes', dict(attributes))
        object.__setattr__(self, 'redacted', _list_of_str(redacted, 'redacted'))

    def _to_ops(self) -> CloudCredential_Ops:
        # ops.model.CloudCredential is frozen with concrete dict/list types;
        # we convert here rather than widening the ops annotations.
        return CloudCredential_Ops(
            auth_type=self.auth_type,
            attributes=dict(self.attributes),
            redacted=list(self.redacted),
        )


@dataclasses.dataclass(frozen=True, init=False)
class CloudSpec:  # ruff: ignore[undocumented-public-class]
    __doc__ = ops.CloudSpec.__doc__

    type: str
    """Type of the cloud."""

    name: str
    """Juju cloud name."""

    region: str | None
    """Region of the cloud."""

    endpoint: str | None
    """Endpoint of the cloud."""

    identity_endpoint: str | None
    """Identity endpoint of the cloud."""

    storage_endpoint: str | None
    """Storage endpoint of the cloud."""

    credential: CloudCredential | None
    """Cloud credentials with key-value attributes."""

    ca_certificates: Sequence[str]
    """A list of CA certificates."""

    skip_tls_verify: bool
    """Whether to skip TLS verification."""

    is_controller_cloud: bool
    """If this is the cloud used by the controller."""

    def __init__(
        self,
        type: str,
        *,
        name: str = 'localhost',
        region: str | None = None,
        endpoint: str | None = None,
        identity_endpoint: str | None = None,
        storage_endpoint: str | None = None,
        credential: CloudCredential | None = None,
        ca_certificates: Iterable[str] = (),
        skip_tls_verify: bool = False,
        is_controller_cloud: bool = False,
    ):
        object.__setattr__(self, 'type', type)
        object.__setattr__(self, 'name', name)
        object.__setattr__(self, 'region', region)
        object.__setattr__(self, 'endpoint', endpoint)
        object.__setattr__(self, 'identity_endpoint', identity_endpoint)
        object.__setattr__(self, 'storage_endpoint', storage_endpoint)
        object.__setattr__(self, 'credential', credential)
        object.__setattr__(
            self, 'ca_certificates', _list_of_str(ca_certificates, 'ca_certificates')
        )
        object.__setattr__(self, 'skip_tls_verify', skip_tls_verify)
        object.__setattr__(self, 'is_controller_cloud', is_controller_cloud)

    def _to_ops(self) -> CloudSpec_Ops:
        # ops.model.CloudSpec is frozen with concrete list typing;
        # we convert here rather than widening the ops annotations.
        return CloudSpec_Ops(
            type=self.type,
            name=self.name,
            region=self.region,
            endpoint=self.endpoint,
            identity_endpoint=self.identity_endpoint,
            storage_endpoint=self.storage_endpoint,
            credential=self.credential._to_ops() if self.credential else None,
            ca_certificates=list(self.ca_certificates),
            skip_tls_verify=self.skip_tls_verify,
            is_controller_cloud=self.is_controller_cloud,
        )


@dataclasses.dataclass(frozen=True, kw_only=True)
class ProxyConfig:
    """Proxy settings from the model's ``juju-*-proxy`` config.

    The default values of each attribute follow Juju's default values for ``juju-*-proxy`` config.
    """

    http: str = ''
    """The HTTP proxy, from the ``juju-http-proxy`` model config."""

    https: str = ''
    """The HTTPS proxy, from the ``juju-https-proxy`` model config."""

    no: tuple[str, ...] = ('127.0.0.1', 'localhost', '::1')
    """Destinations to exclude from proxying, from the ``juju-no-proxy`` model config.

    Scenario joins the entries with commas to set ``JUJU_CHARM_NO_PROXY``.
    """

    def _to_ops(self) -> ProxyConfig_Ops:
        return ProxyConfig_Ops(
            http=self.http or None,
            https=self.https or None,
            no=tuple(entry.strip() for entry in self.no if entry.strip()),
        )


def _generate_secret_id():
    # This doesn't account for collisions, but the odds are so low that it
    # should not be possible in any realistic test run.
    secret_id = ''.join(random.choice(string.ascii_lowercase + string.digits) for _ in range(20))  # ruff: ignore[suspicious-non-cryptographic-random-usage]
    return f'secret:{secret_id}'


@dataclasses.dataclass(frozen=True, init=False)
class Secret:
    """A Juju secret.

    This class is used for both user and charm secrets.
    """

    tracked_content: RawSecretRevisionContents
    """The content of the secret that the charm is currently tracking.

    This is the content the charm will receive with a
    :meth:`ops.Secret.get_content` call."""

    latest_content: RawSecretRevisionContents
    """The content of the latest revision of the secret.

    This is the content the charm will receive with a
    :meth:`ops.Secret.peek_content` call."""

    id: str
    """The Juju ID of the secret.

    This is automatically assigned and should not usually need to be explicitly set.
    """

    owner: Literal['unit', 'app'] | None
    """Indicates if the secret is owned by *this* unit, *this* application, or
    another application/unit.

    If ``None``, the implication is that read access to the secret has been granted
    to this unit.
    """

    remote_grants: Mapping[int, frozenset[str]]
    """Mapping from relation IDs to remote units and applications to which this
    secret has been granted."""

    label: str | None
    """A human-readable label the charm can use to retrieve the secret.

    If this is set, it implies that the charm has previously set the label.
    """
    description: str | None
    """A human-readable description of the secret."""
    expire: datetime.datetime | None
    """The time at which the secret will expire."""
    rotate: SecretRotate | None
    """The rotation policy for the secret."""

    # These are deliberately class attributes (no annotation) rather than
    # dataclass fields, so that they're not part of the generated ``__eq__`` and
    # users cannot pass them to ``__init__``. They're mutated in place by
    # internal code via ``object.__setattr__``.

    # what revision is currently tracked by this charm. Only meaningful if owner=False
    _tracked_revision = 1

    # what revision is the latest for this secret.
    _latest_revision = 1

    def __init__(
        self,
        tracked_content: RawSecretRevisionContents,
        *,
        latest_content: RawSecretRevisionContents | None = None,
        id: str | None = None,
        owner: Literal['unit', 'app'] | None = None,
        remote_grants: Mapping[int, Iterable[str]] = {},
        label: str | None = None,
        description: str | None = None,
        expire: datetime.datetime | None = None,
        rotate: SecretRotate | None = None,
    ):
        self._validate_content(tracked_content, 'tracked_content')
        if latest_content is not None:
            self._validate_content(latest_content, 'latest_content')
        object.__setattr__(self, 'tracked_content', dict(tracked_content))
        object.__setattr__(
            self,
            'latest_content',
            dict(latest_content) if latest_content is not None else dict(tracked_content),
        )
        object.__setattr__(self, 'id', id if id is not None else _generate_secret_id())
        object.__setattr__(self, 'owner', owner)
        object.__setattr__(
            self,
            'remote_grants',
            {
                k: frozenset(_list_of_str(v, f'remote_grants[{k!r}]'))
                for k, v in remote_grants.items()
            },
        )
        object.__setattr__(self, 'label', label)
        object.__setattr__(self, 'description', description)
        object.__setattr__(self, 'expire', expire)
        object.__setattr__(self, 'rotate', rotate)
        object.__setattr__(self, '_tracked_revision', 1)
        # Different latest content means there is a newer revision than the tracked one.
        has_newer = latest_content is not None and dict(latest_content) != dict(tracked_content)
        object.__setattr__(self, '_latest_revision', 2 if has_newer else 1)

    def __hash__(self) -> int:
        return hash(self.id)

    @staticmethod
    def _validate_content(content: Mapping[str, str], name: str):
        if not isinstance(content, dict):
            raise StateValidationError(
                f'Secret.{name} should be a dict, not {type(content)}',
            )
        if not content:
            raise StateValidationError(
                f'Secret.{name} must not be empty; Juju requires at least one key',
            )
        bad = {
            k: v for k, v in content.items() if not isinstance(k, str) or not isinstance(v, str)
        }
        if bad:
            raise StateValidationError(
                f'Secret.{name} should be dict[str, str]; found non-string key(s)/value(s): {bad}',
            )

    def _set_label(self, label: str):
        # bypass frozen dataclass
        object.__setattr__(self, 'label', label)

    def _track_latest_revision(self):
        """Set the current revision to the tracked revision."""
        # bypass frozen dataclass
        object.__setattr__(self, '_tracked_revision', self._latest_revision)
        object.__setattr__(self, 'tracked_content', self.latest_content)

    def _update_metadata(
        self,
        content: RawSecretRevisionContents | None = None,
        label: str | None = None,
        description: str | None = None,
        expire: datetime.datetime | None = None,
        rotate: SecretRotate | None = None,
        new_revision: bool = False,
    ):
        """Update the metadata, and the content if a new revision is being created."""
        # bypass frozen dataclass
        if new_revision:
            object.__setattr__(self, '_latest_revision', self._latest_revision + 1)
        if content:
            object.__setattr__(self, 'latest_content', content)
        if label:
            object.__setattr__(self, 'label', label)
        if description:
            object.__setattr__(self, 'description', description)
        if expire:
            if isinstance(expire, datetime.timedelta):
                expire = datetime.datetime.now() + expire
            object.__setattr__(self, 'expire', expire)
        if rotate:
            object.__setattr__(self, 'rotate', rotate)


def _to_python_attr(s: str):
    """Translate a Juju metadata name (which may contain hyphens) into attribute form.

    This is **lossy** — calling it on an already-hyphen-free name discards no
    information, but a verbatim metadata name like ``foo-bar`` and the
    Python attribute form ``foo_bar`` are not distinguishable afterwards. Use it
    only for matching/dispatch; never round-trip through it to build outgoing
    Juju env vars, since Juju preserves the metadata name verbatim.
    """
    return s.replace('-', '_')


# Juju's naming rules for charm metadata entities. Scenario enforces these
# these so that tests cannot pass with names that a real deployment would reject.
#
# Sources (juju/names and juju/charm, identical in Juju 3.6 and 4.0):
# - relation endpoints: RelationSnippet — underscores ARE allowed.
# - storage: StorageNameSnippet — hyphen-separated, each segment needs a letter.
# - actions: actionNameRule from actions.yaml parsing.
# - containers: Juju passes the name verbatim as the Kubernetes container
#   name, so the RFC 1123 DNS-label rule applies (max 63 characters).
_NAME_RULES: dict[str, tuple[re.Pattern[str], str]] = {
    'relation endpoint': (
        re.compile(r'^[a-z][a-z0-9]*(?:[_-][a-z0-9]+)*$'),
        'lowercase alphanumeric characters separated by single hyphens or '
        'underscores, starting with a letter',
    ),
    'storage': (
        # Each hyphen-separated part after the first is "digits, then a letter,
        # then anything": equivalent to "contains a letter", but without the
        # ambiguity that makes the obvious [a-z0-9]*[a-z][a-z0-9]* backtrack
        # exponentially (on 'a-' + 'aa-' * 26 + '!', for example).
        re.compile(r'^[a-z][a-z0-9]*(?:-[0-9]*[a-z][a-z0-9]*)*$'),
        'lowercase alphanumeric characters separated by single hyphens, '
        'starting with a letter, with each hyphen-separated part '
        'containing at least one letter',
    ),
    'action': (
        re.compile(r'^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$'),
        'lowercase alphanumeric characters and hyphens, starting and '
        'ending with an alphanumeric character',
    ),
    'container': (
        re.compile(r'^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$'),
        'lowercase alphanumeric characters and hyphens, starting and '
        'ending with an alphanumeric character',
    ),
}
_K8S_CONTAINER_NAME_MAX_LENGTH = 63


def _check_name(name: str, kind: str):
    pattern, requirements = _NAME_RULES[kind]
    if not pattern.match(name):
        raise StateValidationError(
            f'invalid {kind} name {name!r}: Juju requires {kind} names to '
            f'consist of {requirements}',
        )


@dataclasses.dataclass(frozen=True)
class Address:
    """An address in a Juju network space."""

    value: str
    """The IP address in the space."""

    _: dataclasses.KW_ONLY

    hostname: str = ''
    """A host name that maps to the address in :attr:`value`."""
    cidr: str = ''
    """The CIDR of the address in :attr:`value`."""

    @property
    def address(self):
        """A deprecated alias for :attr:`value`."""
        return self.value

    @address.setter
    def address(self, value: str):
        object.__setattr__(self, 'value', value)


@dataclasses.dataclass(frozen=True)
class BindAddress:
    """An address bound to a network interface in a Juju space."""

    addresses: Sequence[Address]
    """The addresses in the space."""

    _: dataclasses.KW_ONLY

    interface_name: str = ''
    """The name of the network interface."""
    mac_address: str | None = None
    """The MAC address of the interface."""

    def __post_init__(self):
        # Stored as list for backwards compatibility.
        object.__setattr__(self, 'addresses', list(self.addresses))

    def _hook_tool_output_fmt(self):
        """Dumps itself to dict in the same format the hook command would."""
        dct = {
            'interface-name': self.interface_name,
            'addresses': [dataclasses.asdict(addr) for addr in self.addresses],
        }
        if self.mac_address:
            dct['mac-address'] = self.mac_address
        return dct


@dataclasses.dataclass(frozen=True, init=False)
class Network:
    """A Juju network space.

    Simplifying the Juju "spaces" model, each relation endpoint of the charm is
    associated with a ``Network``, even if charms have not been integrated over
    that endpoint yet.

    If your charm has a relation ``foo``, then the charm will be able, at
    runtime, to do ``self.model.get_binding("foo").network``. The network you'll
    get by doing so is heavily defaulted and good for most use-cases because the
    charm should typically not be concerned about what IP it gets.

    If you want to, you can override any of these networks with a custom one by
    passing it to :attr:`State.networks`::

        state = State(networks={
            Network('foo', [BindAddress([Address('192.0.2.1')])]),
        })
    """

    binding_name: str
    """The name of the network space."""
    bind_addresses: Sequence[BindAddress]
    """Addresses that the charm's application should bind to."""

    ingress_addresses: Sequence[str]
    """Addresses other applications should use to connect to the unit."""
    egress_subnets: Sequence[str]
    """Subnets that other units will see the charm connecting from."""

    def __init__(
        self,
        binding_name: str,
        bind_addresses: Iterable[BindAddress] | None = None,
        *,
        ingress_addresses: Iterable[str] = ('192.0.2.0',),
        egress_subnets: Iterable[str] = ('192.0.2.0/24',),
    ):
        if bind_addresses is None:
            # A fresh default each time: BindAddress.addresses is a list.
            bind_addresses = (BindAddress([Address('192.0.2.0')]),)
        object.__setattr__(self, 'binding_name', binding_name)
        object.__setattr__(self, 'bind_addresses', list(bind_addresses))
        object.__setattr__(
            self, 'ingress_addresses', _list_of_str(ingress_addresses, 'ingress_addresses')
        )
        object.__setattr__(self, 'egress_subnets', _list_of_str(egress_subnets, 'egress_subnets'))

    def __hash__(self) -> int:
        return hash(self.binding_name)

    def _hook_tool_output_fmt(self):
        # dumps itself to dict in the same format the hook command would
        return {
            'bind-addresses': [ba._hook_tool_output_fmt() for ba in self.bind_addresses],
            'egress-subnets': self.egress_subnets,
            'ingress-addresses': self.ingress_addresses,
        }


_next_relation_id_counter = 1


def _next_relation_id(*, update: bool = True):
    """Get the ID the next relation to be created will get.

    Pass update=False if you're only inspecting it.
    Pass update=True if you also want to bump it.
    """
    global _next_relation_id_counter
    cur = _next_relation_id_counter
    if update:
        _next_relation_id_counter += 1
    return cur


# Unit databags no longer default to these keys: they're overlaid when the
# charm reads a databag (see ``RelationBase``). The constant stays because
# pytest-interface-tester imports it to strip the Juju-managed keys before
# checking a databag, and only uses the key names.
_DEFAULT_IP = '192.0.2.0'
_DEFAULT_JUJU_DATABAG: dict[str, str] = {
    'egress-subnets': _DEFAULT_IP,
    'ingress-address': _DEFAULT_IP,
    'private-address': _DEFAULT_IP,
}


# Unlike the other state classes in this module, ``RelationBase`` (and its
# subclasses) still uses the dataclass-generated ``__init__``. This means the
# init signature and the attribute type are the same annotation, so we can't
# advertise "accepts ``Mapping``, attribute is ``dict``" the way the other
# classes do. Rewriting these by hand would be a larger change for limited gain,
# so the asymmetry is deliberate; revisit if the maintenance burden of these
# classes ever changes.
@dataclasses.dataclass(frozen=True)
class RelationBase:
    """Base class for the various types of relation.

    The only mandatory argument to `Relation` (and other relation types) is
    `endpoint`. The `interface` will be derived from the charm's metadata. When
    fully defaulted, there are no remote units, the remote application is
    called ``remote``, only has a single unit ``remote/0``, and nobody has
    written any relation data yet. That is typically the state of a
    relation when the first unit joins it.

    Juju writes ``ingress-address`` and ``egress-subnets`` (and on Juju 3,
    ``private-address``) to each unit's relation data when the unit joins the
    relation. These keys aren't in the state unless the test or the charm puts
    them there, but when the charm reads a unit's data, Scenario adds any that
    are missing. This unit's values come from the :class:`Network` for the
    endpoint, and other units get distinct made-up addresses. To give a unit a
    specific address, set the key in that unit's data. On Juju 4, Scenario
    ignores the charm's changes to ``ingress-address`` and ``egress-subnets`` in
    its own unit data, as Juju does.

    For the details, including where Scenario differs from Juju, see
    :ref:`manage-relations-unit-addresses`.
    """

    endpoint: str
    """Relation endpoint name. Must match some endpoint name defined in the metadata."""

    interface: str | None = None
    """Interface name. Must match the interface name attached to this endpoint in the metadata.
    If left empty, it will be automatically derived from the metadata."""

    _: dataclasses.KW_ONLY

    id: int = dataclasses.field(default_factory=_next_relation_id)
    """Juju relation ID. Every new Relation instance gets a unique one,
    if there's trouble, override."""

    local_app_data: RawDataBagContents = dataclasses.field(default_factory=dict[str, str])
    """This application's databag for this relation."""

    local_unit_data: RawDataBagContents = dataclasses.field(default_factory=dict[str, str])
    """This unit's data for this relation.

    The keys that Juju writes to this unit's data aren't included unless you add
    them. See :class:`RelationBase` for how the charm sees them.
    """

    @property
    def relation_id(self) -> NoReturn:
        """Use `.id` instead of `.relation_id`.

        :private:
        """
        raise AttributeError('use .id instead of .relation_id')

    @property
    def _databags(self):
        """All databags in this relation."""
        yield self.local_app_data
        yield self.local_unit_data

    @property
    def _remote_unit_ids(self) -> tuple[UnitID, ...]:
        """Ids of the units on the other end of this relation."""
        raise NotImplementedError()

    def _get_databag_for_remote(
        self,
        unit_id: int,
    ) -> RawDataBagContents:
        """Return the databag for some remote unit ID."""
        raise NotImplementedError()

    def __post_init__(self):
        if type(self) is RelationBase:
            raise RuntimeError(
                'RelationBase cannot be instantiated directly; '
                'please use Relation, PeerRelation, or SubordinateRelation',
            )

        _check_name(self.endpoint, 'relation endpoint')

        for databag in self._databags:
            self._validate_databag(databag)

        # Deepcopy mutable fields to disassociate from the caller's objects.
        for attr, value in self.__dict__.items():
            if isinstance(value, (dict, list)):
                object.__setattr__(self, attr, copy.deepcopy(value))  # pyright: ignore[reportUnknownArgumentType]

    def __hash__(self) -> int:
        return hash(self.id)

    def _validate_databag(self, databag: Mapping[str, str]):
        if not isinstance(databag, dict):
            raise StateValidationError(
                f'all databags should be dicts, not {type(databag)}',
            )
        for v in databag.values():
            if not isinstance(v, str):
                raise StateValidationError(
                    f'all databags should be Dict[str,str]; found a value of type {type(v)}',
                )


@dataclasses.dataclass(frozen=True, kw_only=True)
class Relation(RelationBase):
    """A relation between the charm and another application."""

    remote_app_name: str = 'remote'
    """The name of the remote application, as in the charm's metadata."""

    # local limit
    limit: int = 1
    """The maximum number of relations on this endpoint."""

    remote_app_data: RawDataBagContents = dataclasses.field(default_factory=dict[str, str])
    """The current content of the application databag."""
    remote_units_data: Mapping[UnitID, RawDataBagContents] = dataclasses.field(
        default_factory=lambda: {0: {}},
    )
    """The current content of the databag for each unit in the relation.

    The keys that Juju writes to the databag aren't included unless you add
    them. See :class:`RelationBase` for how the charm sees them.
    """

    remote_model_uuid: str | None = None
    """The remote model's UUID; uses the main model's UUID if not specified."""

    def __hash__(self) -> int:
        return hash(self.id)

    @property
    def _remote_app_name(self) -> str:
        """Who is on the other end of this relation?"""
        return self.remote_app_name

    @property
    def _remote_unit_ids(self) -> tuple[UnitID, ...]:
        """Ids of the units on the other end of this relation."""
        return tuple(self.remote_units_data)

    def _get_databag_for_remote(self, unit_id: UnitID) -> RawDataBagContents:
        """Return the databag for some remote unit ID."""
        return self.remote_units_data[unit_id]

    @property
    def _databags(self):  # type: ignore
        """All databags in this relation."""
        yield self.local_app_data
        yield self.local_unit_data
        yield self.remote_app_data
        yield from self.remote_units_data.values()


@dataclasses.dataclass(frozen=True, kw_only=True)
class SubordinateRelation(RelationBase):
    """A relation to share data between a subordinate and a principal charm."""

    remote_app_data: RawDataBagContents = dataclasses.field(default_factory=dict[str, str])
    """The current content of the remote application databag."""
    remote_unit_data: RawDataBagContents = dataclasses.field(default_factory=dict[str, str])
    """The current content of the remote unit databag.

    The keys that Juju writes to the databag aren't included unless you add
    them. See :class:`RelationBase` for how the charm sees them.
    """

    remote_app_name: str = 'remote'
    """The name of the remote application that *this unit* is attached to."""
    remote_unit_id: int = 0
    """The ID of the remote unit that *this unit* is attached to."""

    def __hash__(self) -> int:
        return hash(self.id)

    @property
    def _remote_unit_ids(self) -> tuple[int]:
        """Ids of the units on the other end of this relation."""
        return (self.remote_unit_id,)

    def _get_databag_for_remote(self, unit_id: int) -> RawDataBagContents:
        """Return the databag for some remote unit ID."""
        if unit_id != self.remote_unit_id:
            raise ValueError(
                f'invalid unit id ({unit_id}): subordinate relation only has one '
                f'remote and that has id {self.remote_unit_id}',
            )
        return self.remote_unit_data

    @property
    def _databags(self):
        """All databags in this relation."""
        yield self.local_app_data
        yield self.local_unit_data
        yield self.remote_app_data
        yield self.remote_unit_data

    @property
    def remote_unit_name(self) -> str:
        """The full name of the remote unit, in the form ``remote/0``."""
        return f'{self.remote_app_name}/{self.remote_unit_id}'


@dataclasses.dataclass(frozen=True, kw_only=True)
class PeerRelation(RelationBase):
    """A relation to share data between units of the charm."""

    peers_data: Mapping[UnitID, RawDataBagContents] = dataclasses.field(
        default_factory=dict[UnitID, RawDataBagContents],
    )
    """Current contents of the peer databags.

    Note that this does not include data for the unit being tested. Data for
    that unit must be added to :attr:`RelationBase.local_unit_data`. To control
    which unit is being tested, pass ``unit_id`` to the :class:`Context`.

    The keys that Juju writes to the databag aren't included unless you add
    them. See :class:`RelationBase` for how the charm sees them.
    """
    # Consistency checks will validate that *this unit*'s ID is not in here.

    def __hash__(self) -> int:
        return hash(self.id)

    @property
    def _databags(self):  # type: ignore
        """All databags in this relation."""
        yield self.local_app_data
        yield self.local_unit_data
        yield from self.peers_data.values()

    @property
    def _remote_unit_ids(self) -> tuple[UnitID, ...]:
        """Ids of the units on the other end of this relation."""
        return tuple(self.peers_data)

    def _get_databag_for_remote(self, unit_id: UnitID) -> RawDataBagContents:
        """Return the databag for some remote unit ID."""
        return self.peers_data[unit_id]


def _random_model_name():
    space = string.ascii_letters + string.digits
    return ''.join(random.choice(space) for _ in range(20))  # ruff: ignore[suspicious-non-cryptographic-random-usage]


@dataclasses.dataclass(frozen=True)
class Model:
    """The Juju model in which the charm is deployed.

    Charms don't usually need to be aware of the model in which they are
    deployed, but if you need to set the model name or UUID, you can provide a
    ``Model`` to the state::

        ctx = Context(MyCharm)
        state_in = State(model=Model(name='my-model'))
        state_out = ctx.run(ctx.on.start(), state_in)
    """

    name: str = dataclasses.field(default_factory=_random_model_name)
    """The name of the model."""

    _: dataclasses.KW_ONLY

    uuid: str = dataclasses.field(default_factory=lambda: str(uuid4()))
    """A unique identifier for the model, typically generated by Juju."""

    # whatever juju models --format=json | jq '.models[<current-model-index>].type' gives back.
    type: Literal['kubernetes', 'lxd'] = 'kubernetes'
    """The type of Juju model."""

    cloud_spec: CloudSpec | None = None
    """Cloud specification information (metadata) including credentials.

    You can set CloudSpec information in the model, for example::

        cloud_spec=CloudSpec(
            type='lxd',
            endpoint='https://127.0.0.1:8443',
            credential=CloudCredential(
                auth_type='clientcertificate',
                attributes={
                    'client-cert': 'foo',
                    'client-key': 'bar',
                    'server-cert': 'baz',
                },
            ),
        )
        state_in = State(
            model=Model(name='my-vm-model', type='lxd', cloud_spec=cloud_spec),
        )

    The spec will be accessible in the charm via the
    :meth:`self.model.get_cloud_spec() <ops.Model.get_cloud_spec>` method.
    """

    proxy_config: ProxyConfig | None = None
    """Proxy configs from the model's ``juju-*-proxy`` config.

    Scenario sets the matching ``JUJU_CHARM_*_PROXY`` environment variables
    from these values.

    If this is ``None``, Scenario doesn't set any of the environment variables.

    For example::

        proxy_config = ProxyConfig(
            http='http://proxy.example.com:3128',
            https='http://proxy.example.com:3128',
            no=('127.0.0.1', 'localhost', '::1'),
        )
        state_in = State(
            model=Model(proxy_config=proxy_config)
        )

    The configs are available to the charm as
    :attr:`self.model.proxy_config <ops.Model.proxy_config>` attribute.
    """


_CHANGE_IDS = 0


def _generate_new_change_id():
    global _CHANGE_IDS
    _CHANGE_IDS += 1  # type: ignore
    logger.info(
        f'change ID unset; automatically assigning {_CHANGE_IDS}. '
        f'If there are problems, pass one manually.',
    )
    return _CHANGE_IDS


@dataclasses.dataclass(frozen=True, init=False)
class Exec:
    """Mock data for simulated :meth:`ops.Container.exec` calls."""

    command_prefix: Sequence[str]

    return_code: int
    """The return code of the process.

    Use 0 to mock the process ending successfully, and other values for failure.
    """
    stdout: str
    """Any content written to stdout by the process.

    Provide content that the real process would write to stdout, which can be
    read by the charm.
    """
    stderr: str
    """Any content written to stderr by the process.

    Provide content that the real process would write to stderr, which can be
    read by the charm.
    """

    # change ID: used internally to keep track of mocked processes
    _change_id: int

    def __init__(
        self,
        command_prefix: Sequence[str],
        *,
        return_code: int = 0,
        stdout: str = '',
        stderr: str = '',
        # ``_change_id`` is private: users are not expected to pass it, but it
        # stays in ``__init__`` so internal code can construct an Exec with a
        # specific change ID (for example, when round-tripping through pebble).
        _change_id: int | None = None,
    ):
        # Stored as tuple (rather than list) for hashability.
        object.__setattr__(self, 'command_prefix', tuple(command_prefix))
        object.__setattr__(self, 'return_code', return_code)
        object.__setattr__(self, 'stdout', stdout)
        object.__setattr__(self, 'stderr', stderr)
        object.__setattr__(
            self, '_change_id', _change_id if _change_id is not None else _generate_new_change_id()
        )

    def _run(self) -> int:
        return self._change_id


@dataclasses.dataclass(frozen=True, kw_only=True)
class Mount:
    """Maps a local path to a :class:`Container` filesystem."""

    location: str | pathlib.PurePosixPath
    """The location inside of the container."""
    source: str | pathlib.Path
    """The content to provide when the charm does :meth:`ops.Container.pull`."""


def _now_utc():
    return datetime.datetime.now(tz=datetime.timezone.utc)


_next_notice_id_counter = 1


def _next_notice_id(*, update: bool = True):
    """Get the ID the next Pebble notice to be created will get.

    Pass update=False if you're only inspecting it.
    Pass update=True if you also want to bump it.
    """
    global _next_notice_id_counter
    cur = _next_notice_id_counter
    if update:
        _next_notice_id_counter += 1
    return str(cur)


@dataclasses.dataclass(frozen=True, init=False)
class Notice:
    """A Pebble notice."""

    key: str
    """The notice key, a string that differentiates notices of this type.

    This is in the format ``domain/path``; for example:
    ``canonical.com/postgresql/backup`` or ``example.com/mycharm/notice``.
    """

    id: str
    """Unique ID for this notice."""

    user_id: int | None
    """UID of the user who may view this notice (None means notice is public)."""

    type: pebble.NoticeType | str
    """Type of the notice."""

    first_occurred: datetime.datetime
    """The first time one of these notices (type and key combination) occurs."""

    last_occurred: datetime.datetime
    """The last time one of these notices occurred."""

    last_repeated: datetime.datetime
    """The time this notice was last repeated.

    See Pebble's `Notices documentation <https://ubuntu.com/docs/pebble/reference/notices/>`_
    for an explanation of what "repeated" means.
    """

    occurrences: int
    """The number of times one of these notices has occurred."""

    last_data: Mapping[str, str]
    """Additional data captured from the last occurrence of one of these notices."""

    repeat_after: datetime.timedelta | None
    """Minimum time after one of these was last repeated before Pebble will repeat it again."""

    expire_after: datetime.timedelta | None
    """How long since one of these last occurred until Pebble will drop the notice."""

    def __init__(
        self,
        key: str,
        *,
        id: str | None = None,
        user_id: int | None = None,
        type: pebble.NoticeType | str = pebble.NoticeType.CUSTOM,
        first_occurred: datetime.datetime | None = None,
        last_occurred: datetime.datetime | None = None,
        last_repeated: datetime.datetime | None = None,
        occurrences: int = 1,
        last_data: Mapping[str, str] = {},
        repeat_after: datetime.timedelta | None = None,
        expire_after: datetime.timedelta | None = None,
    ):
        object.__setattr__(self, 'key', key)
        object.__setattr__(self, 'id', id if id is not None else _next_notice_id())
        object.__setattr__(self, 'user_id', user_id)
        object.__setattr__(self, 'type', type)
        object.__setattr__(
            self, 'first_occurred', first_occurred if first_occurred is not None else _now_utc()
        )
        object.__setattr__(
            self, 'last_occurred', last_occurred if last_occurred is not None else _now_utc()
        )
        object.__setattr__(
            self, 'last_repeated', last_repeated if last_repeated is not None else _now_utc()
        )
        object.__setattr__(self, 'occurrences', occurrences)
        object.__setattr__(self, 'last_data', dict(last_data))
        object.__setattr__(self, 'repeat_after', repeat_after)
        object.__setattr__(self, 'expire_after', expire_after)

    def _to_ops(self) -> pebble.Notice:
        return pebble.Notice(
            id=self.id,
            user_id=self.user_id,
            type=self.type,
            key=self.key,
            first_occurred=self.first_occurred,
            last_occurred=self.last_occurred,
            last_repeated=self.last_repeated,
            occurrences=self.occurrences,
            last_data=dict(self.last_data),
            repeat_after=self.repeat_after,
            expire_after=self.expire_after,
        )


@dataclasses.dataclass(frozen=True, init=False)
class CheckInfo:
    """A health check for a Pebble workload container."""

    name: str
    """Name of the check."""

    level: pebble.CheckLevel
    """Level of the check.

    This is :attr:`ops.pebble.CheckLevel.UNSET` if the check has no level. Passing
    ``None`` to the constructor is the same as not passing a level.
    """

    startup: pebble.CheckStartup
    """Startup mode of the check."""

    status: pebble.CheckStatus
    """Status of the check.

    :attr:`ops.pebble.CheckStatus.UP` means the check is healthy (the number of
    failures is fewer than the threshold), :attr:`ops.pebble.CheckStatus.DOWN`
    means the check is unhealthy (the number of failures has reached the
    threshold), and :attr:`ops.pebble.CheckStatus.INACTIVE` means the check has
    been stopped, so is not currently running.
    """

    successes: int | None
    """Number of times this check has succeeded.

    Set this to None to simulate an older version of Pebble which doesn't have
    the ``successes`` field (introduced in Pebble v1.23.0).
    """

    failures: int
    """Number of failures since the check last succeeded."""

    threshold: int
    """Failure threshold.

    This is how many consecutive failures for the check to be considered 'down'.
    """

    change_id: pebble.ChangeID | None
    """The ID of the Pebble Change associated with this check.

    Passing ``None`` will automatically assign a new Change ID if the status is
    :attr:`ops.pebble.CheckStatus.UP` or :attr:`ops.pebble.CheckStatus.DOWN`.
    """

    def __init__(
        self,
        name: str,
        *,
        level: pebble.CheckLevel | str | None = None,
        startup: pebble.CheckStartup = pebble.CheckStartup.ENABLED,
        status: pebble.CheckStatus = pebble.CheckStatus.UP,
        successes: int | None = 0,
        failures: int = 0,
        threshold: int = 3,
        change_id: pebble.ChangeID | None = None,
    ):
        object.__setattr__(self, 'name', name)
        level = pebble.CheckLevel.UNSET if level is None else pebble.CheckLevel(level)
        object.__setattr__(self, 'level', level)
        object.__setattr__(self, 'startup', startup)
        object.__setattr__(self, 'status', status)
        object.__setattr__(self, 'successes', successes)
        object.__setattr__(self, 'failures', failures)
        object.__setattr__(self, 'threshold', threshold)
        if change_id is None:
            if self.status == pebble.CheckStatus.INACTIVE:
                change_id = pebble.ChangeID('')
            else:
                change_id = pebble.ChangeID(_generate_new_change_id())
        object.__setattr__(self, 'change_id', change_id)

    def __hash__(self) -> int:
        return hash(self.name)

    def _to_ops(self) -> pebble.CheckInfo:
        return pebble.CheckInfo(
            name=self.name,
            level=self.level,
            startup=self.startup,
            status=self.status,
            successes=self.successes,
            failures=self.failures,
            threshold=self.threshold,
            change_id=self.change_id,
        )


class ServiceStart(Enum):
    """What happens when the charm asks Pebble to start a service."""

    RUNS = 'runs'
    """The service comes up and stays up. This is the default, so nothing
    changes for existing tests that don't declare a :class:`ServiceBehaviour`."""

    FAILS = 'fails'
    """The service never comes up. :meth:`ops.Container.start`,
    :meth:`ops.Container.restart`, :meth:`ops.Container.replan`, and
    :meth:`ops.Container.autostart` all raise :class:`ops.pebble.ChangeError`
    when asked to start this service, matching what real Pebble raises.

    ``start``, ``replan`` and ``autostart`` leave a service that's already
    running alone, so only ``restart`` fails it then. In Pebble, a replan also
    restarts a running service whose configuration has changed. That isn't
    modelled, so use ``restart`` to test it."""

    EXITS = 'exits'
    """The service comes up, and exits some time later.
    :meth:`ops.Container.start`, :meth:`ops.Container.restart`,
    :meth:`ops.Container.replan`, and :meth:`ops.Container.autostart` all
    succeed for this service, because Pebble treats a start as successful once
    the service has stayed up for one second. The exit happens as soon as the
    call returns, so the charm's next Pebble call in the same hook already
    sees it in the service's status, which depends on
    :attr:`ServiceBehaviour.exit_code` and the service's ``on-success`` or
    ``on-failure`` policy.

    ``start``, ``replan`` and ``autostart`` leave a service that's already
    running alone, so only ``restart`` makes it exit again then. In Pebble, a
    replan also restarts a running service whose configuration has changed.
    That isn't modelled, so use ``restart`` to test it.

    If that policy is a shutdown (``shutdown``, ``success-shutdown`` or
    ``failure-shutdown``), the status is
    :attr:`ops.pebble.ServiceStatus.ERROR`, the call still succeeds, and then
    Pebble shuts itself down: every later Pebble call in the run raises
    :class:`ops.pebble.ConnectionError`, and the output state's container has
    ``can_connect=False``."""


class ServiceFailureMode(Enum):
    """How a :attr:`ServiceStart.FAILS` service fails to start.

    Only meaningful when :attr:`ServiceBehaviour.start` is
    :attr:`ServiceStart.FAILS`.
    """

    CRASH = 'crash'
    """The command execs, then exits immediately with
    :attr:`ServiceBehaviour.exit_code`. Pebble fails the start whatever the
    code, and applies the service's ``on-failure`` policy to a nonzero code
    and its ``on-success`` policy to 0. The resulting status is
    :attr:`ops.pebble.ServiceStatus.ERROR` for ``ignore`` after a nonzero
    code, :attr:`ops.pebble.ServiceStatus.INACTIVE` for ``ignore`` after 0,
    or the raw string ``'backoff'`` for ``restart`` (Pebble's default).
    ``'backoff'`` has no :class:`ops.pebble.ServiceStatus` member, so
    ``ServiceInfo.current`` is a plain :class:`str` in that case, exactly as
    with real Pebble.

    If that policy is a shutdown (``shutdown``, ``success-shutdown`` or
    ``failure-shutdown``), the status is
    :attr:`ops.pebble.ServiceStatus.ERROR`, the start still raises
    :class:`ops.pebble.ChangeError` (its text names the action), and then
    Pebble shuts itself down. The output state's container has
    ``can_connect=False``, and later Pebble calls in the run behave as they do
    for any container with ``can_connect=False``: most raise
    :class:`ops.pebble.ConnectionError`, but getting checks or notices, and
    recording a notice, still work. Juju restarts the container afterwards, so
    to test the next hook, set ``can_connect=True`` again in its input state."""

    EXEC_ERROR = 'exec-error'
    """The configured command can't be exec'd at all (for example, the
    binary doesn't exist). The resulting status is always
    :attr:`ops.pebble.ServiceStatus.INACTIVE`: the process never started, so
    Pebble's restart policy never engages."""


@dataclasses.dataclass(frozen=True)
class ServiceBehaviour:
    """Mock data for how a Pebble service behaves when the charm starts it.

    Mirrors :class:`Exec`: the test declares the outcome, and Scenario does
    not derive it from the plan. A service with no declared
    ``ServiceBehaviour`` comes up when started, as it did before, so existing
    tests are unaffected.

    For example, to simulate a service that fails to start::

        Container(
            'workload',
            can_connect=True,
            layers={'base': layer},
            service_behaviours={
                ServiceBehaviour('myapp', start=ServiceStart.FAILS),
            },
        )
    """

    service_name: str
    """The name of the service this behaviour applies to."""

    start: ServiceStart = ServiceStart.RUNS
    """What happens when the charm asks Pebble to start this service."""

    failure_mode: ServiceFailureMode = ServiceFailureMode.CRASH
    """Which way a ``FAILS`` service fails to start. Ignored unless
    :attr:`start` is :attr:`ServiceStart.FAILS`."""

    exit_code: int = 1
    """The code a ``FAILS`` or ``EXITS`` service exits with.

    As in Pebble, 0 selects the service's ``on-success`` policy and any other
    code its ``on-failure`` policy. Ignored for :attr:`ServiceStart.RUNS`,
    and for a ``FAILS`` service whose :attr:`failure_mode` is
    :attr:`ServiceFailureMode.EXEC_ERROR`, since that one never runs."""

    emits: Sequence[Notice] = ()
    """Notices the workload sends when this service starts.

    The notices are recorded whenever the service starts, through
    :meth:`ops.Container.start`, :meth:`ops.Container.restart`,
    :meth:`ops.Container.replan` or :meth:`ops.Container.autostart`, and are
    visible both to the charm during that run and in the output state. The
    charm gets the ``pebble_custom_notice`` event in a later run, as it would
    from Juju, so to test the handler, run the output state with
    ``ctx.on.pebble_custom_notice``.
    A :attr:`ServiceStart.FAILS` service never starts, so it emits nothing; a
    :attr:`ServiceStart.EXITS` service does start, so it does. Pebble leaves a
    service that's already running alone unless it's restarted, so only
    :meth:`ops.Container.restart` makes a running service emit again.

    Only the type, key and data are taken from each declared notice. The ID,
    timestamps and occurrence count are assigned as Pebble assigns them.
    Restarting the service, or starting it again after it stops, gives one
    notice with two occurrences.

    For example::

        Container(
            "workload",
            can_connect=True,
            layers={"base": layer},
            service_behaviours={
                ServiceBehaviour("myapp", emits=[Notice("example.com/started")]),
            },
        )
    """

    def __post_init__(self):
        object.__setattr__(self, 'emits', tuple(self.emits))
        custom = (pebble.NoticeType.CUSTOM, pebble.NoticeType.CUSTOM.value)
        for notice in self.emits:
            if notice.type not in custom:
                raise StateValidationError(
                    f'service {self.service_name!r} emits notice {notice.key!r} of type '
                    f'{notice.type!r}, but a workload can only send custom notices'
                )

    def __hash__(self) -> int:
        # A Notice carries a mapping, so the generated field-wise hash won't
        # do. Hash on the service name instead, as CheckInfo does on its name.
        # Equality still compares every field, emits included. Each Notice
        # gets its own ID, so two behaviours built separately with the same
        # notices aren't equal.
        return hash(self.service_name)


@dataclasses.dataclass(frozen=True, init=False)
class Container:
    """A Kubernetes container where a charm's workload runs."""

    name: str
    """Name of the container, as found in the charm metadata."""

    can_connect: bool
    """When False, all Pebble operations will fail."""

    # This is the base plan. On top of it, one can add layers.
    # We need to model pebble in this way because it's impossible to retrieve the layers from
    # pebble or derive them from the resulting plan (which one CAN get from pebble).
    # So if we are instantiating Container by fetching info from a 'live' charm, the 'layers'
    # will be unknown. all that we can know is the resulting plan (the 'computed plan').
    _base_plan: Mapping[str, Any]
    # We expect most of the user-facing testing to be covered by this 'layers' attribute,
    # as it is all that will be known when unit-testing.
    layers: Mapping[str, pebble.Layer]
    """All :class:`ops.pebble.Layer` definitions that have already been added to the container.

    Note that the layers should be added to the dictionary in the order in which they would have
    been added to Pebble. For layers loaded on Pebble start from the filesystem, this means adding
    them to the dictionary in alphabetical order by filename. For layers loaded via the Pebble API,
    this means adding them in the order of the API calls.
    """

    service_statuses: Mapping[str, pebble.ServiceStatus | str]
    """The current status of each Pebble service running in the container.

    Usually one of the :class:`ops.pebble.ServiceStatus` members. Real Pebble
    can also report statuses that aren't in that enum, such as ``'backoff'``
    for a service waiting to restart. In that case, this is the raw string,
    matching :class:`ops.pebble.ServiceInfo`'s ``current``.
    """

    mounts: Mapping[str, Mount]
    """Provides access to the contents of the simulated container filesystem.

    For example, suppose you want to express that your container has:

    * A file ``/home/foo.py``
    * A directory ``/bin``

    This becomes::

        mounts = {
            'foo': Mount(location='/home/foo.py', source=pathlib.Path('/path/to/local/foo.py')),
            'bin': Mount(location='/bin', source=pathlib.Path('/path/to/local/bin')),
        }

    When your charm runs, the simulated container filesystem will have symlinks to
    ``/path/to/local/foo.py`` and ``/path/to/local/bin`` at the specified locations.

    If you're testing charm code that uses :meth:`ops.pebble.Client.push` to write files
    to the container filesystem, make sure to specify source files/directories that can
    be safely modified.
    """

    execs: frozenset[Exec]
    """Simulate executing commands in the container.

    Specify each command the charm might run in the container and an :class:`Exec`
    containing its return code and any stdout/stderr.

    For example::

        container = Container(
            name='foo',
            execs={
                Exec(['whoami'], return_code=0, stdout='ubuntu'),
                Exec(
                    ['dig', '+short', 'canonical.com'],
                    return_code=0,
                    stdout='185.125.190.20\\n185.125.190.21',
                ),
            }
        )
    """

    notices: Sequence[Notice]
    """Any Pebble notices that already exist in the container."""

    check_infos: frozenset[CheckInfo]
    """All Pebble health checks that have been added to the container."""

    service_behaviours: frozenset[ServiceBehaviour]
    """Simulate what happens when the charm asks Pebble to start a service.

    Specify a :class:`ServiceBehaviour` for each service whose start outcome
    the test needs to control, at most one per service. A service with no
    declared behaviour, or with :attr:`ServiceBehaviour.start` left at the
    default :attr:`ServiceStart.RUNS`, behaves as it always has: it comes up.

    For example::

        container = Container(
            name='foo',
            service_behaviours={
                ServiceBehaviour('myapp', start=ServiceStart.FAILS),
            },
        )
    """

    def __init__(
        self,
        name: str,
        *,
        can_connect: bool = False,
        # ``_base_plan`` is private: users should normally configure the
        # container through ``layers``. It stays in ``__init__`` so internal
        # code can seed a base plan when building a Container from a live
        # charm.
        _base_plan: Mapping[str, Any] = {},
        layers: Mapping[str, pebble.Layer] = {},
        service_statuses: Mapping[str, pebble.ServiceStatus | str] = {},
        mounts: Mapping[str, Mount] = {},
        execs: Iterable[Exec] = (),
        notices: Iterable[Notice] = (),
        check_infos: Iterable[CheckInfo] = (),
        service_behaviours: Iterable[ServiceBehaviour] = (),
    ):
        # Juju passes the charm container name verbatim through to Kubernetes,
        # so the Kubernetes naming rules (RFC 1123 DNS label) apply.
        _check_name(name, 'container')
        if len(name) > _K8S_CONTAINER_NAME_MAX_LENGTH:
            raise StateValidationError(
                f'invalid container name {name!r}: must be at most '
                f'{_K8S_CONTAINER_NAME_MAX_LENGTH} characters long',
            )
        object.__setattr__(self, 'name', name)
        object.__setattr__(self, 'can_connect', can_connect)
        # _base_plan values are arbitrary JSON-ish data, and pebble.Layer is not
        # frozen, so deepcopy to disassociate from the caller's objects.
        object.__setattr__(self, '_base_plan', copy.deepcopy(dict(_base_plan)))
        object.__setattr__(self, 'layers', copy.deepcopy(dict(layers)))
        # ServiceStatus is an enum and Mount is a frozen dataclass, so a shallow
        # copy of the mapping is enough.
        object.__setattr__(self, 'service_statuses', dict(service_statuses))
        object.__setattr__(self, 'mounts', dict(mounts))
        object.__setattr__(self, 'execs', frozenset(execs))
        # Stored as list for backwards compatibility.
        object.__setattr__(self, 'notices', list(notices))
        object.__setattr__(self, 'check_infos', frozenset(check_infos))
        object.__setattr__(self, 'service_behaviours', frozenset(service_behaviours))

    def __hash__(self) -> int:
        return hash(self.name)

    def _render_services(self) -> dict[str, pebble.Service]:
        return pebble_layers.combine_layers(self.layers.items()).services

    @property
    def plan(self) -> pebble.Plan:
        """The 'computed' Pebble plan.

        This is the base plan plus the layers that have been added on top.
        You should run your assertions on this plan, not so much on the layers,
        as those are input data.
        """
        # copied over from ops.testing._TestingPebbleClient.get_plan().
        plan = pebble.Plan(yaml.safe_dump(self._base_plan))
        combined = pebble_layers.combine_layers(self.layers.items())
        for name in sorted(combined.services.keys()):
            plan.services[name] = combined.services[name]
        for name in sorted(combined.checks.keys()):
            plan.checks[name] = combined.checks[name]
        for name in sorted(combined.log_targets.keys()):
            plan.log_targets[name] = combined.log_targets[name]
        # Pebble sections that ops doesn't model, such as workloads.
        pebble_layers.merge_unknown_sections(plan._unknown_fields, combined._unknown_fields)
        return plan

    @property
    def services(self) -> dict[str, pebble.ServiceInfo]:
        """The Pebble services as rendered in the plan."""
        services = self._render_services()
        infos: dict[str, pebble.ServiceInfo] = {}
        names = sorted(services.keys())
        for name in names:
            try:
                service = services[name]
            except KeyError:
                # in pebble, it just returns "nothing matched" if there are 0 matches,
                # but it ignores services it doesn't recognize
                continue
            status = self.service_statuses.get(name, pebble.ServiceStatus.INACTIVE)
            if service.startup == '':
                startup = pebble.ServiceStartup.DISABLED
            else:
                startup = pebble.ServiceStartup(service.startup)
            # Pebble reports some statuses, such as 'backoff', that have no
            # ServiceStatus member, so keep those as the string.
            try:
                current: pebble.ServiceStatus | str = pebble.ServiceStatus(status)
            except ValueError:
                current = status
            info = pebble.ServiceInfo(
                name,
                startup=startup,
                current=current,
            )
            infos[name] = info
        return infos

    def get_filesystem(self, ctx: Context[Any]) -> pathlib.Path:
        """Simulated Pebble filesystem in this context.

        Returns:
            A temporary filesystem containing any files or directories the
            charm pushed to the container.
        """
        return ctx._get_container_root(self.name)

    def get_check_info(self, name: str) -> CheckInfo:
        """Get the check info for a check by name."""
        for check_info in self.check_infos:
            if check_info.name == name:
                return check_info
        raise KeyError(f'check-info: {name} not found in the Container')


def layer_from_rockcraft(path: pathlib.Path | str) -> pebble.Layer:
    """Create a layer from a `rockcraft.yaml` file.

    This is a convenience function to create a Pebble layer from a
    rockcraft.yaml file, that can then be passed to :class:`Container`,
    rather than duplicating the layer content in the test code. For example::

        container = testing.Container(
            name='my-container',
            layers={'rock': layer_from_rockcraft(pathlib.Path('rockcraft.yaml'))},
        )

    Args:
        path: Path to the `rockcraft.yaml` file.
    """
    if isinstance(path, str):
        path = pathlib.Path(path)
    if not path.is_file():
        raise ValueError(f'rockcraft.yaml file not found at {path}')
    with path.open('r') as f:
        rockcraft = yaml.safe_load(f)
    description = (
        f'{rockcraft.get("description", "(no description)")} '
        f'(built from the rockcraft.yaml at {path})'
    )
    layer_dict: pebble.LayerDict = {
        'summary': rockcraft['summary'],
        'description': description,
        'services': rockcraft.get('services', {}),
        'checks': rockcraft.get('checks', {}),
    }
    return pebble.Layer(layer_dict)


_RawStatusLiteral = Literal[
    'waiting',
    'blocked',
    'active',
    'unknown',
    'error',
    'maintenance',
]


@dataclasses.dataclass(frozen=True)
class _EntityStatus:
    """This class represents StatusBase and should not be interacted with directly."""

    # Why not use StatusBase directly? Because that can't be used with
    # dataclasses.asdict to then be JSON-serializable.

    name: _RawStatusLiteral
    message: str = ''

    _entity_statuses: ClassVar[dict[str, type[_EntityStatus]]] = {}

    def __eq__(self, other: Any):
        if isinstance(other, (StatusBase, _EntityStatus)):
            return (self.name, self.message) == (other.name, other.message)
        return super().__eq__(other)

    def __repr__(self):
        status_type_name = self.name.title() + 'Status'
        if self.name == 'unknown':
            return f'{status_type_name}()'
        return f"{status_type_name}('{self.message}')"

    @classmethod
    def from_status_name(
        cls,
        name: _RawStatusLiteral,
        message: str = '',
    ) -> _EntityStatus:
        """Convert the status name, such as 'active', to the class, such as ActiveStatus.

        If ``name`` is "unknown", ``message`` is ignored, because unknown status
        does not have an associated message, and a warning is issued if it is
        not empty.
        """
        if name == 'unknown':
            # UnknownStatus has no message. We ignore message, following ops.StatusBase.from_name.
            if message:
                warnings.warn(
                    f'Unknown status has no message; ignoring {message!r}.',
                    stacklevel=2,
                )
            return UnknownStatus()
        # All subclasses have a default 'name' attribute, but the type checker can't tell that.
        return cls._entity_statuses[name](message=message)  # type:ignore

    @classmethod
    def from_ops(cls, obj: StatusBase) -> _EntityStatus:
        """Convert from the ops.StatusBase object to the matching _EntityStatus object."""
        return cls.from_status_name(obj.name, obj.message)

    def _to_ops(self) -> StatusBase:
        """Convert this object to an ops.StatusBase object."""
        return StatusBase.from_name(self.name, message=self.message)


@dataclasses.dataclass(frozen=True, eq=False, repr=False)
class UnknownStatus(_EntityStatus, ops.UnknownStatus):  # ruff: ignore[undocumented-public-class]
    __doc__ = ops.UnknownStatus.__doc__

    name: Literal['unknown'] = 'unknown'

    def __init__(self):
        super().__init__(name=self.name)


@dataclasses.dataclass(frozen=True, eq=False, repr=False)
class ErrorStatus(_EntityStatus, ops.ErrorStatus):  # ruff: ignore[undocumented-public-class]
    __doc__ = ops.ErrorStatus.__doc__

    name: Literal['error'] = 'error'

    def __init__(self, message: str = ''):
        super().__init__(name='error', message=message)


@dataclasses.dataclass(frozen=True, eq=False, repr=False)
class ActiveStatus(_EntityStatus, ops.ActiveStatus):  # ruff: ignore[undocumented-public-class]
    __doc__ = ops.ActiveStatus.__doc__

    name: Literal['active'] = 'active'

    def __init__(self, message: str = ''):
        super().__init__(name='active', message=message)


@dataclasses.dataclass(frozen=True, eq=False, repr=False)
class BlockedStatus(_EntityStatus, ops.BlockedStatus):  # ruff: ignore[undocumented-public-class]
    __doc__ = ops.BlockedStatus.__doc__

    name: Literal['blocked'] = 'blocked'

    def __init__(self, message: str = ''):
        super().__init__(name='blocked', message=message)


@dataclasses.dataclass(frozen=True, eq=False, repr=False)
class MaintenanceStatus(_EntityStatus, ops.MaintenanceStatus):  # ruff: ignore[undocumented-public-class]
    __doc__ = ops.MaintenanceStatus.__doc__

    name: Literal['maintenance'] = 'maintenance'

    def __init__(self, message: str = ''):
        super().__init__(name='maintenance', message=message)


@dataclasses.dataclass(frozen=True, eq=False, repr=False)
class WaitingStatus(_EntityStatus, ops.WaitingStatus):  # ruff: ignore[undocumented-public-class]
    __doc__ = ops.WaitingStatus.__doc__

    name: Literal['waiting'] = 'waiting'

    def __init__(self, message: str = ''):
        super().__init__(name='waiting', message=message)


_EntityStatus._entity_statuses.update(
    unknown=UnknownStatus,
    error=ErrorStatus,
    active=ActiveStatus,
    blocked=BlockedStatus,
    maintenance=MaintenanceStatus,
    waiting=WaitingStatus,
)


@dataclasses.dataclass(frozen=True, init=False)
class StoredState:
    """Represents unit-local state that persists across events."""

    name: str
    """The attribute in the parent Object where the state is stored.

    For example, ``_stored`` in this class::

        class MyCharm(ops.CharmBase):
            _stored = ops.StoredState()

    """

    owner_path: str | None
    """The path to the owner of this StoredState instance.

    If ``None``, the owner is the Framework. Otherwise, /-separated object names,
    for example MyCharm/MyCharmLib.
    """

    # Ideally, the type here would be only marshallable types, rather than Any.
    # However, it's complex to describe those types, since it's a recursive
    # definition - even in TypeShed the _Marshallable type includes containers
    # like list[Any], which seems to defeat the point.
    content: Mapping[str, Any]
    """The content of the :class:`ops.StoredState` instance."""

    _data_type_name: str

    def __init__(
        self,
        name: str = '_stored',
        *,
        owner_path: str | None = None,
        content: Mapping[str, Any] = {},
        # ``_data_type_name`` is private: users should leave it at the default,
        # which matches the name ops uses for ``StoredStateData``. It stays in
        # ``__init__`` so charms that subclass ``StoredStateData`` can pass the
        # subclass name.
        _data_type_name: str = 'StoredStateData',
    ):
        object.__setattr__(self, 'name', name)
        object.__setattr__(self, 'owner_path', owner_path)
        object.__setattr__(self, 'content', copy.deepcopy(content))
        object.__setattr__(self, '_data_type_name', _data_type_name)

    @property
    def _handle_path(self):
        # Match ops.Handle.path: a Framework-owned object has no parent
        # prefix at all, rather than an empty one.
        if self.owner_path:
            return f'{self.owner_path}/{self._data_type_name}[{self.name}]'
        return f'{self._data_type_name}[{self.name}]'

    def __hash__(self) -> int:
        return hash(self._handle_path)


_RawPortProtocolLiteral = Literal['tcp', 'udp', 'icmp']


@dataclasses.dataclass(frozen=True)
class Port:
    """Represents a port on the charm host.

    Port objects should not be instantiated directly: use :class:`TCPPort`,
    :class:`UDPPort`, or :class:`ICMPPort` instead.
    """

    port: int | None = None
    """The port to open. Required for TCP and UDP; not allowed for ICMP."""

    _: dataclasses.KW_ONLY

    protocol: _RawPortProtocolLiteral = 'tcp'
    """The protocol that data transferred over the port will use."""

    def __post_init__(self):
        if type(self) is Port:
            raise RuntimeError(
                'Port cannot be instantiated directly; please use TCPPort, UDPPort, or ICMPPort',
            )

    # The subclasses use eq=False so that they inherit this, rather than the
    # dataclass-generated __eq__, which would compare the class as well.
    def __eq__(self, other: object) -> bool:
        if isinstance(other, (Port, ops.Port)):
            return (self.protocol, self.port) == (other.protocol, other.port)
        return False

    # This matches the hash of an equal ops.Port, whose fields are the other way around.
    def __hash__(self) -> int:
        return hash((self.protocol, self.port))

    def _to_ops(self) -> ops.Port:
        return ops.Port(port=self.port, protocol=self.protocol)


@dataclasses.dataclass(frozen=True, eq=False)
class TCPPort(Port):
    """Represents a TCP port on the charm host."""

    port: int  # type: ignore
    """The port to open."""
    protocol: _RawPortProtocolLiteral = 'tcp'
    """The protocol that data transferred over the port will use.

    :meta private:
    """

    def __post_init__(self):
        super().__post_init__()
        if not (1 <= self.port <= 65535):
            raise StateValidationError(
                f'`port` outside bounds [1:65535], got {self.port}',
            )


@dataclasses.dataclass(frozen=True, eq=False)
class UDPPort(Port):
    """Represents a UDP port on the charm host."""

    port: int  # type: ignore
    """The port to open."""
    protocol: _RawPortProtocolLiteral = 'udp'
    """The protocol that data transferred over the port will use.

    :meta private:
    """

    def __post_init__(self):
        super().__post_init__()
        if not (1 <= self.port <= 65535):
            raise StateValidationError(
                f'`port` outside bounds [1:65535], got {self.port}',
            )


@dataclasses.dataclass(frozen=True, kw_only=True, eq=False)
class ICMPPort(Port):
    """Represents an ICMP port on the charm host."""

    protocol: _RawPortProtocolLiteral = 'icmp'
    """The protocol that data transferred over the port will use.

    :meta private:
    """

    def __post_init__(self):
        super().__post_init__()
        if self.port is not None:
            raise StateValidationError('`port` cannot be set for `ICMPPort`')


_port_cls_by_protocol = {
    'tcp': TCPPort,
    'udp': UDPPort,
    'icmp': ICMPPort,
}


def _port_from_ops(port: ops.Port) -> Port:
    """Convert an :class:`ops.Port` to the matching Scenario port class."""
    if port.protocol == 'icmp':
        return ICMPPort(port=port.port)
    if port.protocol not in _port_cls_by_protocol:
        raise StateValidationError(f'unknown port protocol {port.protocol!r}')
    if port.port is None:
        raise StateValidationError(f'`port` is required for {port.protocol} ports')
    return _port_cls_by_protocol[port.protocol](port.port)


_next_storage_index_counter = 0  # storage indices start at 0


def _next_storage_index(*, update: bool = True):
    """Get the index (used to be called ID) the next Storage to be created will get.

    Pass update=False if you're only inspecting it.
    Pass update=True if you also want to bump it.
    """
    global _next_storage_index_counter
    cur = _next_storage_index_counter
    if update:
        _next_storage_index_counter += 1
    return cur


@dataclasses.dataclass(frozen=True)
class Storage:
    """Represents an (attached) storage made available to the charm container."""

    name: str
    """The name of the storage, as found in the charm metadata."""

    _: dataclasses.KW_ONLY

    index: int = dataclasses.field(default_factory=_next_storage_index)
    """The index of this storage instance.

    For Kubernetes charms, this will always be 1. For machine charms, each new
    Storage instance gets a new index."""

    def __post_init__(self):
        _check_name(self.name, 'storage')

    def __eq__(self, other: object) -> bool:
        if isinstance(other, (Storage, ops.Storage)):
            return (self.name, self.index) == (other.name, other.index)
        return False

    def get_filesystem(self, ctx: Context[Any]) -> pathlib.Path:
        """Simulated filesystem root in this context."""
        return ctx._get_storage_root(self.name, self.index)


@dataclasses.dataclass(frozen=True, kw_only=True)
class Resource:
    """Represents a resource made available to the charm."""

    name: str
    """The name of the resource, as found in the charm metadata."""
    path: str | pathlib.Path
    """A local path that will be provided to the charm as the content of the resource."""


@dataclasses.dataclass(frozen=True, kw_only=True, init=False)
class State:
    """Represents the Juju-owned portion of a unit's state.

    Roughly speaking, it wraps all hook-tool- and pebble-mediated data a charm can access in its
    lifecycle. For example, status-get will return data from `State.unit_status`, is-leader will
    return data from `State.leader`, and so on.
    """

    config: Mapping[str, str | int | float | bool]
    """The present configuration of this charm."""
    relations: frozenset[RelationBase]
    """All relations that currently exist for this charm."""
    networks: frozenset[Network]
    """Manual overrides for any relation and extra bindings currently provisioned for this charm.
    If a metadata-defined relation endpoint is not explicitly mapped to a Network in this field,
    it will be defaulted.

    .. warning::
        `extra-bindings` is a deprecated, regretful feature in Juju/ops. For completeness we
        support it, but use at your own risk. If a metadata-defined extra-binding is left empty,
        it will be defaulted.
    """
    containers: frozenset[Container]
    """All containers (whether they can connect or not) that this charm is aware of."""
    storages: frozenset[Storage]
    """All **attached** storage instances for this charm.

    If a storage is not attached, omit it from this listing."""

    # we don't use sets to make json serialization easier
    opened_ports: frozenset[Port]
    """Ports opened by Juju on this charm.

    :class:`ops.Port` values passed to the constructor are converted to the
    matching :class:`TCPPort`, :class:`UDPPort` or :class:`ICMPPort`.
    """
    leader: bool
    """Whether this charm has leadership."""
    model: Model
    """The model this charm lives in."""
    secrets: frozenset[Secret]
    """The secrets this charm has access to (as an owner, or as a grantee).

    The presence of a secret in this list entails that the charm can read it.
    Whether it can manage it or not depends on the individual secret's `owner` flag."""
    resources: frozenset[Resource]
    """Resources attached to this charm.

    A resource can be declared in the metadata but not attached, which causes
    :meth:`ops.Resources.fetch` to raise :class:`ops.ModelError`. Unlike Juju,
    ops.testing doesn't check that ``oci-image`` resources are attached
    before a charm runs."""
    planned_units: int
    """Number of non-dying planned units that are expected to be running this application.

    Use with caution."""

    # Represents the OF's event queue. These events will be emitted before the event being
    # dispatched, and represent the events that had been deferred during the previous run.
    # If the charm defers any events during "this execution", they will be appended
    # to this list.
    deferred: Sequence[DeferredEvent]
    """Events that have been deferred on this charm by some previous execution."""
    stored_states: frozenset[StoredState]
    """Contents of a charm's stored state."""

    # the current statuses.
    app_status: _EntityStatus
    """Status of the application."""
    unit_status: _EntityStatus
    """Status of the unit."""
    workload_version: str
    """Workload version."""

    def __init__(
        self,
        *,
        config: Mapping[str, str | int | float | bool] | None = None,
        relations: Iterable[RelationBase] = (),
        networks: Iterable[Network] = (),
        containers: Iterable[Container] = (),
        storages: Iterable[Storage] = (),
        opened_ports: Iterable[Port | ops.Port] = (),
        leader: bool = False,
        model: Model | None = None,
        secrets: Iterable[Secret] = (),
        resources: Iterable[Resource] = (),
        planned_units: int = 1,
        deferred: Iterable[DeferredEvent] = (),
        stored_states: Iterable[StoredState] = (),
        app_status: _EntityStatus | StatusBase | None = None,
        unit_status: _EntityStatus | StatusBase | None = None,
        workload_version: str = '',
    ):
        object.__setattr__(self, 'config', dict(config) if config is not None else {})
        object.__setattr__(self, 'leader', leader)
        object.__setattr__(self, 'model', model if model is not None else Model())
        object.__setattr__(self, 'planned_units', planned_units)
        object.__setattr__(self, 'deferred', list(deferred))
        object.__setattr__(self, 'workload_version', workload_version)

        # Handle status conversion from ops types.
        for name, val in [('app_status', app_status), ('unit_status', unit_status)]:
            if val is None:
                object.__setattr__(self, name, UnknownStatus())
            elif isinstance(val, _EntityStatus):
                object.__setattr__(self, name, val)
            elif isinstance(val, StatusBase):
                object.__setattr__(self, name, _EntityStatus.from_ops(val))
            else:
                raise TypeError(f'Invalid status.{name}: {val!r}')

        # Normalise ops.Port to scenario Port.
        normalised_ports = frozenset(
            _port_from_ops(port) if isinstance(port, ops.Port) else port for port in opened_ports
        )
        object.__setattr__(self, 'opened_ports', normalised_ports)

        # Normalise ops.Storage to scenario Storage.
        normalised_storage = frozenset(
            Storage(name=storage.name, index=storage.index)
            if isinstance(storage, ops.Storage)
            else storage
            for storage in storages
        )
        object.__setattr__(self, 'storages', normalised_storage)

        # ops.Container, ops.Model, ops.Relation, ops.Secret should not be instantiated by
        # charmers.
        # ops.Network does not have the relation name, so cannot be converted.
        # ops.Resources does not contain the source of the resource, so cannot be converted.
        # ops.StoredState is not convenient to initialise with data, so not useful here.

        object.__setattr__(self, 'relations', frozenset(relations))
        object.__setattr__(self, 'networks', frozenset(networks))
        object.__setattr__(self, 'containers', frozenset(containers))
        object.__setattr__(self, 'secrets', frozenset(secrets))
        object.__setattr__(self, 'resources', frozenset(resources))
        object.__setattr__(self, 'stored_states', frozenset(stored_states))

    def _update_workload_version(self, new_workload_version: str):
        """Update the current app version and record the previous one."""
        # We don't keep a full history because we don't expect the app version to change more
        # than once per hook.

        # bypass frozen dataclass
        object.__setattr__(self, 'workload_version', new_workload_version)

    def _update_status(
        self,
        new_status: _EntityStatus,
        is_app: bool = False,
    ):
        """Update the current app/unit status."""
        name = 'app_status' if is_app else 'unit_status'
        # bypass frozen dataclass
        object.__setattr__(self, name, new_status)

    def _update_opened_ports(self, new_ports: frozenset[Port]):
        """Update the current opened ports."""
        # bypass frozen dataclass
        object.__setattr__(self, 'opened_ports', new_ports)

    def _update_secrets(self, new_secrets: frozenset[Secret]):
        """Update the current secrets."""
        # bypass frozen dataclass
        object.__setattr__(self, 'secrets', new_secrets)

    def get_container(self, container: str, /) -> Container:
        """Get container from this State, based on its name."""
        for state_container in self.containers:
            if state_container.name == container:
                return state_container
        raise KeyError(f'container: {container} not found in the State')

    def get_network(self, binding_name: str, /) -> Network:
        """Get network from this State, based on its binding name."""
        for network in self.networks:
            if network.binding_name == binding_name:
                return network
        raise KeyError(f'network: {binding_name} not found in the State')

    def get_secret(
        self,
        *,
        id: str | None = None,
        label: str | None = None,
    ) -> Secret:
        """Get secret from this State, based on the secret's id or label."""
        if id is None and label is None:
            raise ValueError('An id or label must be provided.')

        for secret in self.secrets:
            if (
                (id and label and secret.id == id and secret.label == label)
                or (id and label is None and secret.id == id)
                or (id is None and label and secret.label == label)
            ):
                return secret
        raise KeyError('secret: not found in the State')

    def get_stored_state(
        self,
        stored_state: str,
        /,
        *,
        owner_path: str | None = None,
    ) -> StoredState:
        """Get stored state from this State, based on the stored state's name and owner_path."""
        for ss in self.stored_states:
            if ss.name == stored_state and ss.owner_path == owner_path:
                return ss
        raise ValueError(f'stored state: {stored_state} not found in the State')

    def get_storage(
        self,
        storage: str,
        /,
        *,
        index: int = 0,
    ) -> Storage:
        """Get storage from this State, based on the storage's name and index."""
        for state_storage in self.storages:
            if state_storage.name == storage and state_storage.index == index:
                return state_storage
        raise ValueError(
            f'storage: name={storage}, index={index} not found in the State',
        )

    @overload
    def get_relation(self, relation: int, /) -> RelationBase: ...
    @overload
    def get_relation(self, relation: _RelationType, /) -> _RelationType: ...
    def get_relation(self, relation: int | RelationBase, /) -> RelationBase:
        """Get relation from this State, based on the relation's id.

        Args:
            relation: A relation ID, or a relation object from a previous state.
                If a relation object is passed, its ID is used to find the relation, and the
                type and endpoint of the found relation are validated against it.

        Raises:
            KeyError: If no relation matching the id is found.
            ValueError: If a relation object is passed but the found relation
                has a mismatched type or endpoint.
        """
        rel_id = relation.id if isinstance(relation, RelationBase) else relation
        for state_relation in self.relations:
            if state_relation.id == rel_id:
                if isinstance(relation, RelationBase) and (
                    (type(state_relation), state_relation.endpoint)
                    != (type(relation), relation.endpoint)
                ):
                    raise ValueError(
                        f'State.get_relation() result does not match\n'
                        f'Called with:\n{relation!r}\n'
                        f'Found:\n{state_relation!r}\n'
                    )
                return state_relation
        raise KeyError(f'relation: id={rel_id} not found in the State')

    def get_relations(self, endpoint: str) -> tuple[RelationBase, ...]:
        """Get all relations on this endpoint from the current state.

        The endpoint is matched verbatim against the names declared in the
        charm's metadata — pass ``foo-bar`` to find a relation declared as
        ``foo-bar``, not ``foo_bar``.
        """
        return tuple(r for r in self.relations if r.endpoint == endpoint)

    @classmethod
    def from_context(
        cls,
        ctx: Context[CharmType],
        *,
        # If provided, these merge with or replace the generated versions.
        config: Mapping[str, str | int | float | bool] | None = None,
        relations: Iterable[RelationBase] | None = None,
        containers: Iterable[Container] | None = None,
        storages: Iterable[Storage] | None = None,
        stored_states: Iterable[StoredState] | None = None,
        **kwargs: Unpack[_StateKwargsRest],
    ) -> State:
        """Create a State from the charm context.

        The initial data is loaded from the metadata in the context:

        * `config` is loaded from the metadata's `config` field
        * `relations` are loaded from the metadata's `requires`, `provides`, and `peers` fields
        * `containers` are loaded from the metadata's `containers` field, and
          are created with `can_connect=True`
        * `storages` are loaded from the metadata's `storage` field
        * `stored_states` are added if found as class attributes of the charm

        This simulates a Juju state where all the related charms have been
        integrated, and all the containers have been created, but no data has
        been added to the relations or stored states.

        Any additional keyword arguments will be passed to the State __init__,
        for example::

            state_in = State.from_context(
                ctx,
                leader=True,
                unit_status=testing.ActiveStatus(),
            )

        Items that are found in the metadata and are also in the passed
        arguments will be merged, with the passed values taking precedence.
        """
        meta = ctx._charm_spec.meta
        spec_config = ctx._charm_spec.config
        config = dict(config) if config is not None else {}
        if spec_config:
            options = spec_config.get('options', {})
            for option, details in options.items():
                if option not in config and 'default' in details:
                    config[option] = details['default']
        relations = set(relations or ())
        for relation_type in ('requires', 'provides', 'peers'):
            for endpoint, details in meta.get(relation_type, {}).items():
                if any(rel.endpoint == endpoint for rel in relations):
                    continue
                if relation_type == 'peers':
                    relation_class = PeerRelation
                elif details.get('scope') == 'container':
                    relation_class = SubordinateRelation
                else:
                    relation_class = Relation
                relations.add(relation_class(endpoint, details['interface']))
        containers = set(containers or ())
        for container_name in meta.get('containers', {}):
            if any(c.name == container_name for c in containers):
                continue
            containers.add(Container(name=container_name, can_connect=True))
        storages = set(storages or ())
        for storage_name in meta.get('storage', {}):
            if any(s.name == storage_name for s in storages):
                continue
            storages.add(Storage(name=storage_name))
        stored_states = set(stored_states or ())
        for attr in dir(ctx._charm_spec.charm_type):
            value = getattr(ctx._charm_spec.charm_type, attr)
            if isinstance(value, ops.StoredState):
                owner_path = ctx._charm_spec.charm_type.handle_kind
                if any(ss.name == attr and ss.owner_path == owner_path for ss in stored_states):
                    continue
                stored_states.add(StoredState(attr, owner_path=owner_path))
        return cls(
            config=config,
            relations=relations,
            containers=containers,
            storages=storages,
            stored_states=stored_states,
            **kwargs,
        )


def _is_valid_charmcraft_25_metadata(meta: dict[str, Any]):
    # Check whether this dict has the expected mandatory metadata fields according to the
    # charmcraft >2.5 charmcraft.yaml schema
    if (config_type := meta.get('type')) != 'charm':
        logger.debug(
            f'Not a charm: charmcraft yaml config ``.type`` is {config_type!r}.',
        )
        return False
    if not all(field in meta for field in {'name', 'summary', 'description'}):
        logger.debug('Not a charm: charmcraft yaml misses some required fields')
        return False
    return True


def _apply_extensions(meta: dict[str, Any], extensions: list[str]) -> None:
    """Merge charmcraft extension defaults into the charm metadata in place.

    Extension defaults are applied first, then the local charmcraft.yaml
    values are merged on top, simulating what ``charmcraft expand-extensions``
    does.

    Raises:
        ValueError: if the local charmcraft.yaml defines keys that overlap
            with what the extension provides (matching ``charmcraft pack``
            behaviour).
    """
    for ext_name in extensions:
        ext_meta = _charmcraft_extensions.METADATA.get(ext_name, {})
        ext_config = _charmcraft_extensions.CONFIG.get(ext_name, {})
        ext_actions = _charmcraft_extensions.ACTIONS.get(ext_name, {})

        if not ext_meta and not ext_config and not ext_actions:
            warnings.warn(
                f'Unknown charmcraft extension {ext_name!r}; ignoring. '
                "Ensure you're running the latest ops, and open an issue if this persists.",
                stacklevel=2,
            )
            continue

        # Merge metadata: for dicts, error on overlapping keys
        # (matching charmcraft behaviour). For lists, combine them.
        for key, ext_value in ext_meta.items():
            if key not in meta:
                meta[key] = copy.deepcopy(ext_value)
            elif isinstance(ext_value, dict) and isinstance(meta[key], dict):
                ext_dict = cast('dict[str, Any]', ext_value)
                overlap = set(ext_dict) & set(meta[key])
                if overlap:
                    raise ValueError(
                        f'overlapping keys {overlap} in {key} of '
                        f'charmcraft.yaml which conflict with the '
                        f'{ext_name} extension, please rename or remove them'
                    )
                merged_dict: dict[str, Any] = copy.deepcopy(ext_dict)
                merged_dict.update(meta[key])
                meta[key] = merged_dict
            elif isinstance(ext_value, list) and isinstance(meta[key], list):
                ext_list = cast('list[Any]', ext_value)
                merged_list: list[Any] = copy.deepcopy(ext_list)
                merged_list.extend(i for i in meta[key] if i not in merged_list)
                meta[key] = merged_list
            else:
                raise ValueError(
                    'Conflict between local and extension metadata. '
                    'Please check that your charmcraft.yaml is valid'
                )

        # Merge config options; error on overlapping keys.
        if ext_config:
            local_config = meta.get('config', {})
            local_options = local_config.get('options', {})
            overlap = set(ext_config) & set(local_options)
            if overlap:
                raise ValueError(
                    f'overlapping keys {overlap} in config.options of '
                    f'charmcraft.yaml which conflict with the '
                    f'{ext_name} extension, please rename or remove them'
                )
            merged_options = copy.deepcopy(ext_config)
            merged_options.update(local_options)
            meta['config'] = {'options': merged_options}

        # Merge actions; error on overlapping keys.
        if ext_actions:
            local_actions = meta.get('actions', {})
            overlap = set(ext_actions) & set(local_actions)
            if overlap:
                raise ValueError(
                    f'overlapping keys {overlap} in actions of '
                    f'charmcraft.yaml which conflict with the '
                    f'{ext_name} extension, please rename or remove them'
                )
            merged_actions = copy.deepcopy(ext_actions)
            merged_actions.update(local_actions)
            meta['actions'] = merged_actions


@dataclasses.dataclass(frozen=True)
class _CharmSpec(Generic[_CharmTypeCo]):
    """Charm spec."""

    charm_type: type[_CharmTypeCo]
    meta: Mapping[str, Any]
    actions: Mapping[str, Any] | None = None
    config: Mapping[str, Any] | None = None

    # autoloaded means: we are running a 'real' charm class, living in some
    # /src/charm.py, and the metadata files are 'real' metadata files.
    is_autoloaded: bool = False

    @staticmethod
    def _load_metadata_legacy(charm_root: pathlib.Path):
        """Load metadata from charm projects created with Charmcraft < 2.5."""
        # back in the days, we used to have separate metadata.yaml, config.yaml and actions.yaml
        # files for charm metadata.
        metadata_path = charm_root / 'metadata.yaml'
        meta: dict[str, Any] = (
            yaml.safe_load(metadata_path.read_text()) if metadata_path.exists() else {}
        )

        config_path = charm_root / 'config.yaml'
        config = yaml.safe_load(config_path.read_text()) if config_path.exists() else None

        actions_path = charm_root / 'actions.yaml'
        actions = yaml.safe_load(actions_path.read_text()) if actions_path.exists() else None
        return meta, config, actions

    @staticmethod
    def _load_metadata(charm_root: pathlib.Path):
        """Load metadata from charm projects created with Charmcraft >= 2.5.

        If the ``charmcraft.yaml`` contains an ``extensions`` key (e.g.
        ``extensions: [flask-framework]``), the extension's metadata, config,
        and actions are merged in before the values are returned, simulating
        what ``charmcraft expand-extensions`` does at pack time.
        """
        metadata_path = charm_root / 'charmcraft.yaml'
        meta: dict[str, Any] = (
            yaml.safe_load(metadata_path.read_text()) if metadata_path.exists() else {}
        )
        if not _is_valid_charmcraft_25_metadata(meta):
            meta = {}

        # Apply charmcraft extensions before extracting config/actions.
        extensions = meta.pop('extensions', None)
        if extensions:
            _apply_extensions(meta, extensions)

        config = meta.pop('config', None)
        actions = meta.pop('actions', None)
        return meta, config, actions

    @staticmethod
    def _load_metadata_or_legacy(
        charm_root: pathlib.Path,
    ) -> tuple[dict[str, Any], dict[str, Any] | None, dict[str, Any] | None]:
        """Load metadata from ``charmcraft.yaml``, or from the legacy files if it has none.

        Raises:
            MetadataNotFoundError: if neither has any metadata.
        """
        # attempt to load metadata from unified charmcraft.yaml
        meta, config, actions = _CharmSpec._load_metadata(charm_root)

        if not meta:
            # try to load using legacy metadata.yaml/actions.yaml/config.yaml files
            meta, config, actions = _CharmSpec._load_metadata_legacy(charm_root)

        if not meta:
            # still no metadata? bug out
            raise MetadataNotFoundError(
                f'invalid charm root {charm_root!r}; '
                f'expected to contain at least a `charmcraft.yaml` file '
                f"(or a `metadata.yaml` file if it's an old charm).",
            )
        return meta, config, actions

    @staticmethod
    def autoload(charm_type: type[CharmType]) -> _CharmSpec[CharmType]:
        """Construct a ``_CharmSpec`` object by looking up the metadata from the charm's repo root.

        Will attempt to load the metadata off the ``charmcraft.yaml`` file
        """
        charm_source_path = pathlib.Path(inspect.getfile(charm_type))
        charm_root = charm_source_path.parent.parent
        meta, config, actions = _CharmSpec._load_metadata_or_legacy(charm_root)
        return _CharmSpec(
            charm_type=charm_type,
            meta=meta,
            actions=actions,
            config=config,
            is_autoloaded=True,
        )

    def get_all_relations(self) -> list[tuple[str, dict[str, str]]]:
        """A list of all relation endpoints defined in the metadata."""
        return list(
            chain(
                self.meta.get('requires', {}).items(),
                self.meta.get('provides', {}).items(),
                self.meta.get('peers', {}).items(),
            ),
        )


@dataclasses.dataclass(frozen=True)
class DeferredEvent:
    """An event that has been deferred to run prior to the next Juju event.

    Tests should not instantiate this class directly: use the
    :meth:`Event.deferred` method of the event instead. For
    example::

        ctx = Context(MyCharm)
        deferred_start = ctx.on.start().deferred(handler=MyCharm._on_start)
        state = State(deferred=[deferred_start])
    """

    handle_path: str
    owner: str
    observer: str

    # needs to be marshal.dumps-able.
    snapshot_data: dict[Any, Any] = dataclasses.field(default_factory=dict[Any, Any])

    # It would be nicer if people could do something like:
    #   `isinstance(state.deferred[0], ops.StartEvent)`
    # than comparing with the string names, but there's only one `Event`
    # class in Scenario, and it also needs to be created from the context,
    # which is not available here. For the ops classes, it's complex to create
    # them because they need a Handle.
    @property
    def name(self):
        """A comparable name for the event."""
        return self.handle_path.split('/')[-1].split('[')[0]


class _EventType(str, Enum):
    FRAMEWORK = 'framework'
    BUILTIN = 'builtin'
    RELATION = 'relation'
    ACTION = 'action'
    SECRET = 'secret'  # ruff: ignore[hardcoded-password-string]  # This is not an actual secret.
    STORAGE = 'storage'
    WORKLOAD = 'workload'
    CUSTOM = 'custom'


class _EventPath(str):
    if TYPE_CHECKING:  # pragma: no cover
        python_name: str
        owner_path: list[str]
        python_suffix: str
        juju_prefix: str
        type: _EventType

    def __new__(cls, string: str):
        instance = super().__new__(cls, string)

        raw_name = string.split('.')[-1]
        instance.owner_path = string.split('.')[:-1] or ['on']

        # `python_name` is the Python-attribute form: what the event is called
        # on `charm.on`, and the event kind ops uses in handle paths (for
        # example ``foo_bar_pebble_ready`` for container ``foo-bar``).
        instance.python_name = _to_python_attr(raw_name)
        instance.python_suffix, instance.type = _EventPath._get_suffix_and_type(
            instance.python_name,
        )
        # The prefix is sliced from the raw string by length so the entity
        # name is preserved verbatim (e.g. ``foo-bar`` in
        # ``foo-bar_pebble_ready``): Juju hook names keep the metadata name
        # exactly as declared, and only the suffix is known to be hyphenated.
        instance.juju_prefix = raw_name[: len(raw_name) - len(instance.python_suffix)]

        return instance

    @staticmethod
    def _get_suffix_and_type(s: str) -> tuple[str, _EventType]:
        for suffix in _RELATION_EVENTS_SUFFIX:
            if s.endswith(suffix):
                return suffix, _EventType.RELATION

        if s.endswith(_ACTION_EVENT_SUFFIX):
            return _ACTION_EVENT_SUFFIX, _EventType.ACTION

        if s in _SECRET_EVENTS:
            return s, _EventType.SECRET

        if s in _FRAMEWORK_EVENTS:
            return s, _EventType.FRAMEWORK

        # Whether the event name indicates that this is a storage event.
        for suffix in _STORAGE_EVENTS_SUFFIX:
            if s.endswith(suffix):
                return suffix, _EventType.STORAGE

        # Whether the event name indicates that this is a workload event.
        if s.endswith(_PEBBLE_READY_EVENT_SUFFIX):
            return _PEBBLE_READY_EVENT_SUFFIX, _EventType.WORKLOAD
        if s.endswith(_PEBBLE_CUSTOM_NOTICE_EVENT_SUFFIX):
            return _PEBBLE_CUSTOM_NOTICE_EVENT_SUFFIX, _EventType.WORKLOAD
        if s.endswith(_PEBBLE_CHECK_FAILED_EVENT_SUFFIX):
            return _PEBBLE_CHECK_FAILED_EVENT_SUFFIX, _EventType.WORKLOAD
        if s.endswith(_PEBBLE_CHECK_RECOVERED_EVENT_SUFFIX):
            return _PEBBLE_CHECK_RECOVERED_EVENT_SUFFIX, _EventType.WORKLOAD

        if s in _BUILTIN_EVENTS:
            # The whole name is the suffix, so that the Juju hook name gets
            # hyphenated (for example ``update_status`` -> ``update-status``).
            return s, _EventType.BUILTIN

        return '', _EventType.CUSTOM


@final
@dataclasses.dataclass(frozen=True)
class Event:
    """An event to run against a charm.

    Get an event by calling the appropriate method of :attr:`Context.on`, and
    pass it to :meth:`Context.run`. For example::

        ctx = Context(MyCharm)
        ctx.run(ctx.on.start(), State())

    Tests should not instantiate this class directly: the methods of
    :class:`CharmEvents` make sure that the event is consistent with the
    component that it is about (the relation, container, secret, and so on).
    The constructor is not part of the public API, and its arguments may
    change in any release.
    """

    # The name of the event, for example ``start``, ``config_changed``,
    # ``my_relation_joined``, or ``{custom}.MyConsumer.lib_changed``.
    _raw_path: str

    # The entity that the event is about, if any.
    _storage: Storage | None = None
    _relation: RelationBase | None = None
    _relation_remote_unit_id: int | None = None
    _relation_departed_unit_id: int | None = None
    _secret: Secret | None = None
    # For secret-remove and secret-expired, the revision that the event is about.
    _secret_revision: int | None = None
    _container: Container | None = None
    _notice: Notice | None = None
    _check_info: CheckInfo | None = None
    _action: _Action | None = None

    # For custom events, the bound event and the arguments to emit it with. The
    # charm object *must* have an attribute that is an instance of the same
    # emitter type.
    _custom_event: ops.BoundEvent | None = None
    _custom_event_args: Iterable[Any] = dataclasses.field(default_factory=tuple)
    _custom_event_kwargs: Mapping[str, Any] = dataclasses.field(default_factory=dict[str, Any])

    # These are derived from _raw_path in __post_init__ via object.__setattr__
    # (frozen dataclass), so they're excluded from init.
    _path: _EventPath = dataclasses.field(init=False, repr=False)
    # The event name as Juju provides it.
    _juju_name: str = dataclasses.field(init=False)

    def __post_init__(self):
        path = _EventPath(self._raw_path)
        object.__setattr__(self, '_path', path)
        # This is the hook name as Juju provides it: the entity name
        # (container/relation/storage) carries verbatim from the path; only
        # the event-type suffix is hyphenated. (Not meaningful for action or
        # custom events, which have no Juju hook name.)
        object.__setattr__(
            self,
            '_juju_name',
            f'{path.juju_prefix}{path.python_suffix.replace("_", "-")}',
        )

    @property
    def name(self) -> str:
        """The event name.

        For Juju events, this is the Juju hook name with hyphens replaced by
        underscores. The name consists of a prefix, naming the entity the event
        is about, and a suffix, denoting the type of event. For example, a
        change on relation endpoint ``foo-bar`` runs the Juju hook
        ``foo-bar-relation-changed``, and the event name is
        ``foo_bar_relation_changed``. Events that are not about an entity, such
        as ``update_status``, have no prefix.

        For custom events, this is the event's attribute name on its emitter,
        without the emitter or library name. For example, an event observed
        as ``self.consumer.on.lib_changed`` has the name ``lib_changed``.
        """
        return self._path.python_name

    @property
    def _owner_path(self) -> list[str]:
        """Path to the ObjectEvents instance owning this event.

        If this event is defined on the toplevel charm class, it should be ['on'].
        """
        return self._path.owner_path

    @property
    def _is_relation_event(self) -> bool:
        """Whether the event name indicates that this is a relation event."""
        return self._path.type is _EventType.RELATION

    @property
    def _is_action_event(self) -> bool:
        """Whether the event name indicates that this is an action event."""
        return self._path.type is _EventType.ACTION

    @property
    def _is_secret_event(self) -> bool:
        """Whether the event name indicates that this is a secret event."""
        return self._path.type is _EventType.SECRET

    @property
    def _is_storage_event(self) -> bool:
        """Whether the event name indicates that this is a storage event."""
        return self._path.type is _EventType.STORAGE

    @property
    def _is_workload_event(self) -> bool:
        """Whether the event name indicates that this is a workload event."""
        return self._path.type is _EventType.WORKLOAD

    @property
    def _is_custom_event(self) -> bool:
        """Whether the event name indicates that this is a custom event."""
        return self._custom_event is not None

    # this method is private because _CharmSpec is not quite user-facing; also,
    # the user should know.
    def _is_builtin_event(self, charm_spec: _CharmSpec[CharmType]) -> bool:
        """Determine whether the event is a custom-defined one or a builtin one."""
        event_name = self.name

        # simple case: this is an event type owned by our charm base.on
        if hasattr(charm_spec.charm_type.on, event_name):
            return hasattr(CharmEvents, event_name)

        # this could be an event defined on some other Object, e.g. a charm lib.
        # We don't support (yet) directly emitting those, but they COULD have names that conflict
        # with events owned by the base charm. E.g. if the charm has a `foo` relation, the charm
        # will get a  charm.on.foo_relation_created. Your charm lib is free to define its own
        # `foo_relation_created`  custom event, because its handle will be
        # `charm.lib.on.foo_relation_created` and therefore be  unique and the Framework is happy.
        # However, our Event data structure ATM has no knowledge of which Object/Handle it is
        # owned by. So the only thing we can do right now is: check whether the event name,
        # assuming it is owned by the charm, LOOKS LIKE that of a builtin event or not.
        return self._path.type is not _EventType.CUSTOM

    def deferred(self, handler: Callable[..., Any], event_id: int = 1) -> DeferredEvent:
        """Construct a deferred event from this event.

        The framework simulates the ops notice queue. The queue is responsible
        for keeping track of the deferred event handlers. On the input side, you
        can verify that if the charm triggers with this and that notice in its
        queue (they would be there because they had been deferred in the
        previous run), then the output state is valid. For example::

            class MyCharm(ops.CharmBase):
                def __init__(self, framework: ops.Framework):
                    super().__init__(framework)
                    framework.observe(self.on.update_status, self._on_update_status)
                    framework.observe(self.on.start, self._on_start)

                def _on_update_status(self, event: ops.UpdateStatusEvent):
                    event.defer()

                def _on_start(self, event: ops.StartEvent):
                    event.defer()

            def test_start_on_deferred_update_status():
                ctx = Context(MyCharm)
                state_in = State(
                    deferred=[
                        ctx.on.update_status().deferred(handler=MyCharm._on_update_status)
                    ]
                )
                state_out = ctx.run(ctx.on.start(), state_in)
                assert len(state_out.deferred) == 2
                assert state_out.deferred[1].name == 'start'

        Args:
            handler: the method of the charm class that would have handled the
                event, for example ``MyCharm._on_start``.
            event_id: the position of the event in the simulated notice queue.
        """
        handler_repr = repr(handler)
        handler_re = re.compile(r'<function (.*) at .*>')
        match = handler_re.match(handler_repr)
        if not match:
            raise ValueError(
                f'cannot construct DeferredEvent from {handler}; please create one manually.',
            )
        qualname_parts = match.groups()[0].split('.')
        if len(qualname_parts) < 2 or qualname_parts[-2] == '<locals>':
            raise ValueError(
                f'cannot construct DeferredEvent from {handler}: the handler must be a method '
                'of an ops.Object subclass, such as MyCharm._on_start.',
            )
        owner_name, handler_name = qualname_parts[-2:]
        handle_path = f'{owner_name}/on/{self.name}[{event_id}]'

        # Many events have no snapshot data: install, start, stop, remove, config-changed,
        # upgrade-charm, pre-series-upgrade, post-series-upgrade, leader-elected,
        # leader-settings-changed, collect-metrics
        snapshot_data: dict[str, Any] = {}

        # fixme: at this stage we can't determine if the event is a builtin one or not; if it is
        #  not, then the coming checks are meaningless: the custom event could be named like a
        #  relation event but not *be* one.
        if self._is_workload_event:
            # Enforced by the consistency checker, but for type checkers:
            assert self._container is not None
            snapshot_data['container_name'] = self._container.name
            if self._notice:
                if hasattr(self._notice.type, 'value'):
                    notice_type = cast('pebble.NoticeType', self._notice.type).value
                else:
                    notice_type = str(self._notice.type)
                snapshot_data.update(
                    {
                        'notice_id': self._notice.id,
                        'notice_key': self._notice.key,
                        'notice_type': notice_type,
                    },
                )
            elif self._check_info:
                snapshot_data['check_name'] = self._check_info.name

        elif self._is_relation_event:
            # Enforced by the consistency checker, but for type checkers:
            assert self._relation is not None
            relation = self._relation
            if isinstance(relation, PeerRelation):
                # FIXME: relation.unit for peers should point to <this unit>, but we
                #  don't have access to the local app name in this context.
                remote_app = 'local'
            elif isinstance(relation, (Relation, SubordinateRelation)):
                remote_app = relation.remote_app_name
            else:
                raise RuntimeError(f'unexpected relation type: {relation!r}')

            snapshot_data.update(
                {
                    'relation_name': relation.endpoint,
                    'relation_id': relation.id,
                    'app_name': remote_app,
                },
            )
            if (
                not self.name.endswith(('_created', '_broken'))
                and self._relation_remote_unit_id is not None
            ):
                snapshot_data['unit_name'] = f'{remote_app}/{self._relation_remote_unit_id}'
            if self.name.endswith('_departed'):
                departing_unit_id = self._relation_departed_unit_id
                if departing_unit_id is None:
                    departing_unit_id = self._relation_remote_unit_id
                if departing_unit_id is not None:
                    snapshot_data['departing_unit'] = f'{remote_app}/{departing_unit_id}'

        elif self._is_storage_event:
            # Enforced by the consistency checker, but for type checkers:
            assert self._storage is not None
            snapshot_data.update(
                {
                    'storage_name': self._storage.name,
                    'storage_index': self._storage.index,
                    # "storage_location": str(self._storage.get_filesystem(self._context)),
                },
            )

        elif self._is_secret_event:
            # Enforced by the consistency checker, but for type checkers:
            assert self._secret is not None
            snapshot_data.update(
                {'secret_id': self._secret.id, 'secret_label': self._secret.label},
            )
            if self.name.endswith(('_remove', '_expired')):
                snapshot_data['secret_revision'] = self._secret_revision

        elif self._is_action_event:
            # Enforced by the consistency checker, but for type checkers:
            assert self._action is not None
            snapshot_data['id'] = self._action.id

        return DeferredEvent(
            handle_path,
            owner_name,
            handler_name,
            snapshot_data=snapshot_data,
        )


# Some charms' tests import this class as ``_Event``.
_Event = Event

_next_action_id_counter = 1


def _next_action_id(*, update: bool = True):
    """Get the ID the next action to be created will get.

    Pass update=False if you're only inspecting it.
    Pass update=True if you also want to bump it.
    """
    global _next_action_id_counter
    cur = _next_action_id_counter
    if update:
        _next_action_id_counter += 1
    # Juju currently uses numbers for the ID, but in the past used UUIDs, so
    # we need these to be strings.
    return str(cur)


@dataclasses.dataclass(frozen=True)
class _Action:
    """A ``juju run`` command.

    Used to simulate ``juju run``, passing in any parameters. For example::

        def test_backup_action():
            ctx = Context(MyCharm)
            state = ctx.run(
                ctx.on.action('do-backup', params={'filename': 'foo'}),
                State(),
            )
            assert ctx.action_results == ...
    """

    name: str
    """Juju action name, as found in the charm metadata."""

    _: dataclasses.KW_ONLY

    params: Mapping[str, AnyJson] = dataclasses.field(default_factory=dict[str, AnyJson])
    """Parameter values passed to the action.

    Parameters that aren't passed get their default from the action's metadata, as in Juju."""

    id: str = dataclasses.field(default_factory=_next_action_id)
    """Juju action ID.

    Every action invocation is automatically assigned a new one. Override in
    the rare cases where a specific ID is required."""

    def __post_init__(self):
        _check_name(self.name, 'action')

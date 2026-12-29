# Copyright 2023 Canonical Ltd.
# See LICENSE file for licensing details.

"""Check that the state is consistent with the context.

The :meth:`check_consistency` function is the primary entry point for the
consistency checks. Calling it ensures that the :class:`State` and the event,
in combination with the ``Context``, is viable in Juju. For example, Juju can't
emit a ``foo-relation-changed`` event on your charm unless your charm has
declared a ``foo`` relation endpoint in its metadata.

Normally, there is no need to explicitly call this function; that happens
automatically behind the scenes whenever you trigger an event.

If you have a clear false negative, are explicitly testing 'edge',
inconsistent situations, or for whatever reason the checker is in your way, you
can set the ``SCENARIO_SKIP_CONSISTENCY_CHECKS`` environment variable and skip
it altogether.
"""

from __future__ import annotations

import marshal
import os
import re
from collections import Counter, defaultdict
from collections.abc import Callable, Hashable, Iterable, Sequence
from numbers import Number
from typing import TYPE_CHECKING, Any, NamedTuple, cast

from ops import ActionMeta, JujuVersion, pebble
from ops.charm import _default_additional_properties

from . import _juju_unit_settings
from ._runtime import _departing_unit_is_remote
from ._runtime import logger as scenario_logger
from .errors import InconsistentScenarioError
from .state import (
    CharmType,
    PeerRelation,
    SubordinateRelation,
    _Action,
    _CharmSpec,
)

if TYPE_CHECKING:  # pragma: no cover
    from .state import Event, State

logger = scenario_logger.getChild('consistency_checker')


class Results(NamedTuple):
    """Consistency checker return type.

    Each consistency check function returns a ``Results`` instance with the
    warnings and errors found during the check.
    """

    errors: Iterable[str]
    warnings: Iterable[str]


def check_consistency(
    state: State,
    event: Event,
    charm_spec: _CharmSpec[Any],
    juju_version: str,
    unit_id: int,
):
    """Validate the combination of a state, event, charm spec, Juju version, and unit.

    When invoked, it performs a series of checks that validate that the state is
    consistent with itself, with the event being emitted, the charm metadata,
    and so on.

    This function performs some basic validation of the combination of inputs
    that goes into a test and determines if the scenario is a
    realistic/plausible/consistent one.

    A scenario is inconsistent if it can practically never occur because it
    contradicts the Juju model. For example: Juju guarantees that upon calling
    ``config-get``, a charm will only ever get the keys it declared in its
    config metadata, so a :class:`scenario.State` declaring some config keys
    that are not in the charm's ``charmcraft.yaml`` is nonsense, and the
    combination of the two is inconsistent.
    """
    if os.getenv('SCENARIO_SKIP_CONSISTENCY_CHECKS'):
        logger.info('skipping consistency checks.')
        return

    # Parsed by JujuVersion so that a tagged version such as 3.6-beta1 works.
    version = JujuVersion(juju_version)

    errors: list[str] = []
    warnings: list[str] = []

    checks: tuple[Callable[..., Results]] = (
        check_containers_consistency,
        check_config_consistency,
        check_resource_consistency,
        check_event_consistency,
        check_secrets_consistency,
        check_storages_consistency,
        check_relation_consistency,
        check_network_consistency,
        check_cloudspec_consistency,
        check_storedstate_consistency,
    )  # type: ignore
    for check in checks:
        results = check(
            state=state,
            event=event,
            charm_spec=charm_spec,
            juju_version=version,
            unit_id=unit_id,
        )
        errors.extend(results.errors)
        warnings.extend(results.warnings)

    if errors:
        err_fmt = '\n'.join(errors)
        raise InconsistentScenarioError(
            f'Inconsistent scenario. The following errors were found: {err_fmt}',
        )
    if warnings:
        err_fmt = '\n'.join(warnings)
        logger.warning(
            f'This scenario is probably inconsistent. Double check, and ignore this '
            f"warning if you're sure. "
            f'The following warnings were found: {err_fmt}',
        )


def _duplicates(kind: str, field: str, keys: Iterable[Hashable]) -> list[str]:
    """Describe each key that appears more than once.

    Call this for each State collection whose entities must have unique identifiers,
    such as ``(c.name for c in state.containers)``. The entities compare by every field,
    so a State's frozenset can hold two that share an identifier but differ elsewhere,
    which isn't possible with a real Juju.
    """
    return [
        f'duplicate {kind} in State: {field} {key!r} appears {n} times.'
        for key, n in Counter(keys).items()
        if n > 1
    ]


def check_resource_consistency(
    *,
    state: State,
    charm_spec: _CharmSpec[CharmType],
    **_kwargs: Any,
) -> Results:
    """Check the internal consistency of the resources from metadata and in `State`."""
    errors: list[str] = []
    warnings: list[str] = []

    errors.extend(_duplicates('resource', 'name', (r.name for r in state.resources)))
    resources_from_meta = set(charm_spec.meta.get('resources', {}))
    resources_from_state = {resource.name for resource in state.resources}
    if not resources_from_meta.issuperset(resources_from_state):
        errors.append(
            f'any and all resources passed to State.resources need to have been defined in '
            f'metadata.yaml. Metadata resources: {resources_from_meta}; '
            f'State.resources: {resources_from_state}.',
        )
    return Results(errors, warnings)


def check_event_consistency(
    *,
    event: Event,
    charm_spec: _CharmSpec[CharmType],
    state: State,
    juju_version: JujuVersion,
    **_kwargs: Any,
) -> Results:
    """Check the internal consistency of the ``Event`` data structure.

    For example, it checks that a relation event has a relation instance, and that
    the relation endpoint name matches the event prefix.
    """
    errors: list[str] = []
    warnings: list[str] = []

    if not event._is_builtin_event(charm_spec):
        # This is a custom event - we can't make assumptions about its name and
        # semantics. It doesn't really make sense to do checks that are designed
        # for relations, workloads, and so on - most likely those will end up
        # with false positives. Realistically, we can't know about what the
        # requirements for the custom event are (in terms of the state), so we
        # skip everything here. Perhaps in the future, custom events could
        # optionally include some sort of state metadata that made testing
        # consistency possible?
        warnings.append(
            'this is a custom event; if its name makes it look like a builtin one '
            '(for example, a relation event, or a workload event), you might get '
            'some false-negative consistency checks.',
        )
        return Results(errors, warnings)

    if event._is_relation_event:
        _check_relation_event(charm_spec, event, state, errors, warnings)

    if event._is_workload_event:
        _check_workload_event(charm_spec, event, state, errors, warnings)

    if event._is_action_event:
        _check_action_event(charm_spec, event, state, juju_version, errors, warnings)

    if event._is_storage_event:
        _check_storage_event(charm_spec, event, state, errors, warnings)

    return Results(errors, warnings)


def _check_relation_event(
    charm_spec: _CharmSpec[CharmType],
    event: Event,
    state: State,
    errors: list[str],
    warnings: list[str],
):
    if not event._relation:
        errors.append(
            'cannot construct a relation event without the relation instance. Please pass one.',
        )
    else:
        if event._path.juju_prefix != event._relation.endpoint:
            errors.append(
                f'relation event prefix {event._path.juju_prefix!r} does not match the relation '
                f'endpoint name {event._relation.endpoint!r} (the endpoint name must appear '
                'exactly as declared in the charm metadata).',
            )
        if event._relation not in state.relations:
            errors.append(
                f'cannot emit {event.name} because relation {event._relation.id} is not in the '
                f'state (a relation with the same ID is not sufficient - you must '
                f'pass the object in the state to the event).',
            )


def _check_workload_event(
    charm_spec: _CharmSpec[CharmType],
    event: Event,
    state: State,
    errors: list[str],
    warnings: list[str],
):
    if not event._container:
        errors.append(
            'cannot construct a workload event without the container instance. Please pass one.',
        )
    else:
        if event._path.juju_prefix != event._container.name:
            errors.append(
                f'workload event prefix {event._path.juju_prefix!r} does not match the container '
                f'name {event._container.name!r} (the container name must appear exactly '
                f'as declared in the charm metadata).',
            )
        if event._container not in state.containers:
            errors.append(
                f'cannot emit {event.name} because container {event._container.name} '
                f'is not in the state (a container with the same name is not '
                f'sufficient. You must pass the object in the state to the event).',
            )
        if not event._container.can_connect:
            warnings.append(
                f'you **can** fire {event.name} while the container cannot connect, '
                "but that's most likely not what you want.",
            )
        names = Counter(exe.command_prefix for exe in event._container.execs)
        if dupes := [n for n in names if names[n] > 1]:
            errors.append(
                f'container {event._container.name} has duplicate command prefixes: {dupes}',
            )


def _check_action_event(
    charm_spec: _CharmSpec[CharmType],
    event: Event,
    state: State,
    juju_version: JujuVersion,
    errors: list[str],
    warnings: list[str],
):
    action = event._action
    if not action:
        errors.append(
            'cannot construct an action event without the action instance. Please pass one.',
        )
        return

    elif event._path.juju_prefix != action.name:
        errors.append(
            f'action event prefix {event._path.juju_prefix!r} does not match the action '
            f'name {action.name!r}.',
        )
    if action.name not in (charm_spec.actions or ()):
        errors.append(
            f'action event {event.name} refers to action {action.name} '
            f'which is not declared in the charm metadata (actions.yaml).',
        )
        return

    _check_action_param_types(charm_spec, action, juju_version, errors, warnings)


def _check_storage_event(
    charm_spec: _CharmSpec[CharmType],
    event: Event,
    state: State,
    errors: list[str],
    warnings: list[str],
):
    storage = event._storage
    meta = charm_spec.meta

    if not storage:
        errors.append(
            'cannot construct a storage event without the Storage instance. Please pass one.',
        )
    elif event._path.juju_prefix != storage.name:
        errors.append(
            f'storage event prefix {event._path.juju_prefix!r} does not match the storage '
            f'name {storage.name!r} (the storage name must appear exactly as declared '
            f'in the charm metadata).',
        )
    elif storage.name not in meta['storage']:
        errors.append(
            f'storage event {event.name} refers to storage {storage.name} '
            f"which is not declared in the charm metadata (metadata.yaml) under 'storage'.",
        )
    elif storage not in state.storages:
        errors.append(
            f'cannot emit {event.name} because storage {storage.name} '
            f'is not in the state (an object with the same name and index is not '
            f'sufficient - you must pass the object in the state to the event).',
        )


def _check_action_param_types(
    charm_spec: _CharmSpec[CharmType],
    action: _Action,
    juju_version: JujuVersion,
    errors: list[str],
    warnings: list[str],
):
    actions = charm_spec.actions
    if not actions:
        return

    to_python_type = {
        'string': str,
        'boolean': bool,
        'integer': int,
        'number': Number,
        'array': Sequence,
        'object': dict,
        'null': type(None),
    }
    expected_param_type: dict[str, Any] = {}
    action_spec = cast('dict[str, Any]', actions[action.name] or {})
    action_meta = ActionMeta(action.name, action_spec)
    # The default for additionalProperties depends on the Juju version the test
    # runs under, not on the test runner's JUJU_VERSION. ActionMeta reads its
    # default from the environment, so the checker derives the default separately.
    additional_properties = action_spec.get(
        'additionalProperties', _default_additional_properties(juju_version)
    )
    action_params = cast('dict[str, dict[str, Any]]', action_meta.parameters)
    for par_name, par_spec in action_params.items():
        value = par_spec.get('type')
        if not value:
            errors.append(
                f'action parameter {par_name} has no type. '
                f'Charmcraft will be unhappy about this. ',
            )
            continue

        # JSON schema allows a list of types, such as ["string", "null"].
        type_names = cast('list[Any]', value) if isinstance(value, list) else [value]
        try:
            expected_param_type[par_name] = tuple(to_python_type[name] for name in type_names)
        except (KeyError, TypeError):
            warnings.append(
                f'unknown data type declared for parameter {par_name}: type={value}. '
                f'Cannot consistency-check.',
            )

    for provided_param_name, provided_param_value in action.params.items():
        if provided_param_name not in action_params:
            if not additional_properties:
                errors.append(
                    f'param {provided_param_name} is not a valid parameter for {action.name}: '
                    'missing from action specification',
                )
            continue
        expected_type = expected_param_type.get(provided_param_name)
        if expected_type is None:
            declared_type = action_params[provided_param_name].get('type')
            # A missing type has already been reported.
            if declared_type:
                errors.append(
                    f'param {provided_param_name} has an unknown data type declared: '
                    f'type={declared_type}',
                )
            continue
        # bool is a subclass of int, but JSON Schema's integer and number
        # don't accept a boolean.
        if not isinstance(provided_param_value, expected_type) or (
            isinstance(provided_param_value, bool) and bool not in expected_type
        ):
            expected = ' or '.join(t.__name__ for t in expected_type)
            errors.append(
                f'param {provided_param_name} is of type {type(provided_param_value).__name__}: '
                f'expecting {expected}',
            )


def check_storages_consistency(
    *,
    state: State,
    charm_spec: _CharmSpec[CharmType],
    **_kwargs: Any,
) -> Results:
    """Check the consistency of the `State` storages with the charm_spec metadata."""
    state_storage = state.storages
    meta_storage = (charm_spec.meta or {}).get('storage', {})
    errors: list[str] = []

    if missing := {s.name for s in state_storage}.difference(
        set(meta_storage.keys()),
    ):
        errors.append(
            f'some storages passed to State were not defined in metadata.yaml: {missing}',
        )

    seen: list[tuple[str, int]] = []
    for s in state_storage:
        tag = (s.name, s.index)
        if tag in seen:
            errors.append(
                f'duplicate storage in State: storage {s.name} with index {s.index} '
                f'occurs multiple times in State.storages.',
            )
        seen.append(tag)

    return Results(errors, [])


def _is_secret_identifier(value: str | int | float | bool) -> bool:
    """Return true iff the value is in the form `secret:{secret id}`."""
    # cf. https://github.com/juju/juju/blob/13eb9df3df16a84fd471af8a3c95ddbd04389b71/core/secrets/secret.go#L48
    return bool(re.match(r'secret:[0-9a-z]{20}$', str(value)))


def _is_int(value: object) -> bool:
    """Return true iff the value is an int, and not a bool, which is a subclass of int."""
    return isinstance(value, int) and not isinstance(value, bool)


# The config option types, each with a check for the values a charm can get
# from Juju for an option of that type.
# https://github.com/juju/schema/blob/v1.2.0/numeric.go
_CONFIG_TYPE_CHECKS: dict[str, Callable[[object], bool]] = {
    'boolean': lambda value: isinstance(value, bool),
    'string': lambda value: isinstance(value, str),
    'secret': lambda value: isinstance(value, str),
    'int': _is_int,
    # Juju 4.1 and later accept ``integer`` as another name for ``int``.
    'integer': _is_int,
    'float': lambda value: isinstance(value, (int, float)) and not isinstance(value, bool),
}

# The first Juju version with each config option type that hasn't always existed.
_CONFIG_TYPE_JUJU_VERSIONS = {'secret': '3.4', 'integer': '4.1'}


def _config_value_has_type(value: object, type_name: str) -> bool:
    """Report whether a charm can get this value for a config option of this type.

    The rules match what a charm gets from Juju: an ``int`` option doesn't
    accept a bool (although ``bool`` is a subclass of ``int`` in Python), and
    a ``float`` option accepts an int. A ``secret`` option only needs to be a
    string here; whether it is a valid secret URI is checked separately.

    Raises:
        ValueError: if ``type_name`` is not a Juju config option type.
    """
    try:
        check = _CONFIG_TYPE_CHECKS[type_name]
    except KeyError:
        raise ValueError(f'unknown config option type {type_name!r}') from None
    return check(value)


def check_config_consistency(
    *,
    state: State,
    charm_spec: _CharmSpec[CharmType],
    juju_version: JujuVersion,
    **_kwargs: Any,
) -> Results:
    """Check the consistency of the :class:`scenario.State` config with the charm_spec config."""
    state_config = state.config
    meta_config = (charm_spec.config or {}).get('options', {})
    errors: list[str] = []

    for key, value in state_config.items():
        if key not in meta_config:
            errors.append(
                f'config option {key!r} in state.config but not specified in config.yaml or '
                f'charmcraft.yaml.',
            )
            continue

        expected_type_name = meta_config[key].get('type', None)
        if not expected_type_name:
            errors.append(f"config.yaml invalid; option {key!r} has no 'type'.")
            continue

        first_version = _CONFIG_TYPE_JUJU_VERSIONS.get(expected_type_name)
        if expected_type_name not in _CONFIG_TYPE_CHECKS:
            errors.append(
                f"config invalid for option {key!r}: 'type' {expected_type_name} unknown",
            )

        elif first_version is not None and juju_version < first_version:
            errors.append(
                f"config invalid for option {key!r}: 'type' {expected_type_name} needs Juju "
                f'{first_version} or later. Set the juju_version to {first_version}+ to use it.',
            )

        elif not _config_value_has_type(value, expected_type_name):
            errors.append(
                f'config invalid; option {key!r} should be of type {expected_type_name} '
                f'but is of type {type(value).__name__}.',
            )

        elif expected_type_name == 'secret' and not _is_secret_identifier(value):
            errors.append(
                f'config invalid: option {key!r} value {value!r} is not valid.',
            )

    return Results(errors, [])


def check_secrets_consistency(
    *,
    event: Event,
    state: State,
    juju_version: JujuVersion,
    **_kwargs: Any,
) -> Results:
    """Check the consistency of any :class:`scenario.Secret` in the :class:`scenario.State`."""
    errors = _duplicates('secret', 'id', (s.id for s in state.secrets))
    if not event._is_secret_event:
        return Results(errors, [])

    assert event._secret is not None
    if event._secret not in state.secrets:
        secret_key = event._secret.id if event._secret.id else event._secret.label
        errors.append(
            f'cannot emit {event.name} because secret {secret_key} is not in the state '
            f'(a secret with the same ID is not sufficient - you must pass the object '
            f'in the state to the event).',
        )
    elif not juju_version.has_secrets:
        errors.append(
            f'secrets are not supported in the specified juju version {juju_version}. '
            f'Should be at least 3.0.3.',
        )

    return Results(errors, [])


def check_network_consistency(
    *,
    state: State,
    event: Event,
    charm_spec: _CharmSpec[CharmType],
    **_kwargs: Any,
) -> Results:
    """Check the consistency of any :class:`scenario.Network` in the :class:`scenario.State`."""
    errors = _duplicates('network', 'binding_name', (n.binding_name for n in state.networks))

    meta_bindings = set(charm_spec.meta.get('extra-bindings', ()))
    # add the implicit juju-info binding so we can override its network without
    # having to declare a relation for it in metadata
    implicit_bindings = {'juju-info'}
    all_relations = charm_spec.get_all_relations()
    # Juju binds every relation endpoint, including container-scoped ones.
    endpoints = {endpoint for endpoint, _ in all_relations}

    state_bindings = {network.binding_name for network in state.networks}
    if diff := state_bindings.difference(meta_bindings.union(endpoints).union(implicit_bindings)):
        errors.append(
            f'Some network bindings defined in State are not in the metadata: {diff}.',
        )

    if collisions := endpoints.intersection(meta_bindings):
        errors.append(
            f'Extra bindings and relation endpoints cannot share the same name: {collisions}.',
        )

    return Results(errors, [])


def check_relation_consistency(
    *,
    state: State,
    event: Event,
    charm_spec: _CharmSpec[CharmType],
    juju_version: JujuVersion,
    unit_id: int,
    **_kwargs: Any,
) -> Results:
    """Check the consistency of any relations in the :class:`scenario.State`."""
    errors: list[str] = []
    warnings: list[str] = []

    peer_relations_meta = charm_spec.meta.get('peers', {}).items()
    all_relations_meta = charm_spec.get_all_relations()

    def _get_relations(r: str):
        try:
            return state.get_relations(r)
        except ValueError:
            return ()

    # check relation types
    for endpoint, _ in peer_relations_meta:
        for relation in _get_relations(endpoint):
            if not isinstance(relation, PeerRelation):
                errors.append(
                    f'endpoint {endpoint} is a peer relation; '
                    f'expecting relation to be of type PeerRelation, got {type(relation)}',
                )

    known_endpoints = [a[0] for a in all_relations_meta]
    for relation in state.relations:
        if (ep := relation.endpoint) not in known_endpoints:
            errors.append(f'relation endpoint {ep} is not declared in metadata.')

    seen_ids: set[int] = set()
    for endpoint, relation_meta in all_relations_meta:
        expected_sub = relation_meta.get('scope', '') == 'container'
        relations = _get_relations(endpoint)
        for relation in relations:
            if relation.id in seen_ids:
                errors.append(
                    f'duplicate relation ID: {relation.id} is claimed '
                    f'by multiple Relation instances',
                )

            seen_ids.add(relation.id)
            is_sub = isinstance(relation, SubordinateRelation)
            if is_sub and not expected_sub:
                errors.append(
                    f'endpoint {endpoint} is not a subordinate relation; '
                    f'expecting relation to be of type Relation, '
                    f'got {type(relation)}',
                )
            if expected_sub and not is_sub:
                errors.append(
                    f'endpoint {endpoint} is not a subordinate relation; '
                    f'expecting relation to be of type SubordinateRelation, '
                    f'got {type(relation)}',
                )

    # check for duplicate endpoint names
    seen_endpoints: set[str] = set()
    for endpoint, _ in all_relations_meta:
        if endpoint in seen_endpoints:
            errors.append('duplicate endpoint name in metadata.')
            break
        seen_endpoints.add(endpoint)

    # make sure that a peer relation doesn't have data for its own unit in peers_data
    for relation in state.relations:
        if not isinstance(relation, PeerRelation):
            continue
        if unit_id in relation.peers_data:
            errors.append(
                f'`peers_data` should only contain data for other units, not '
                f'for the unit under test (unit {unit_id}). '
                f'Instead of `peers_data={{{unit_id}: x, other_unit: y}}`, use '
                f'`peers_data={{other_unit: y}}, local_unit_data=x`.',
            )

    # The charm can't change some of the keys that Juju writes to its own unit
    # data, so if they're in the input state, they must have the values that
    # Juju would have written.
    for relation in state.relations:
        expected = _juju_unit_settings.local_unit_keys(state, relation.endpoint, juju_version)
        for key, value in relation.local_unit_data.items():
            if key not in _juju_unit_settings.JUJU_MANAGED_KEYS:
                continue
            if _juju_unit_settings.charm_can_write(key, juju_version):
                continue
            if _juju_unit_settings.same_value(key, value, expected.get(key)):
                continue
            from_network = f'would be {expected[key]!r}' if key in expected else "wouldn't be set"
            warnings.append(
                f'the local unit data for relation {relation.id} has {key}={value!r}, '
                f'but on Juju {juju_version} only Juju sets that key, from the network '
                f'for {relation.endpoint!r}, so it {from_network}. To change the '
                f'address, put a Network for {relation.endpoint!r} in State.networks.',
            )

    # relation-joined, relation-changed, and relation-departed must all provide
    # a remote unit, either explicitly or by having at least one remote unit
    # with data. relation-departed can also get it from the departing unit.
    if (
        event.name.endswith(('_relation_joined', '_relation_changed', '_relation_departed'))
        and event._relation_remote_unit_id is None
        and event._relation is not None  # Another check will have complained if it is None.
        and not _departing_unit_is_remote(event, unit_id)
    ):
        try:
            relation = state.get_relation(event._relation.id)
        except KeyError:
            # Another check will already have complained about this.
            pass
        else:
            remote_units = relation._remote_unit_ids
            if len(remote_units) == 0:
                errors.append(f'{event.name!r} must provide a remote unit. Pass in `remote_unit`.')
            elif len(remote_units) == 1:
                warnings.append(
                    f'{event.name!r} is implicitly using {remote_units[0]} as the remote unit. '
                    f'Consider passing `remote_unit` explicitly.'
                )
            else:
                warnings.append(
                    f'{event.name!r} is implicitly using one unit from {remote_units} as the '
                    f'remote unit. Consider passing `remote_unit` explicitly.'
                )

    return Results(errors, warnings)


def check_containers_consistency(
    *,
    state: State,
    event: Event,
    charm_spec: _CharmSpec[CharmType],
    **_kwargs: Any,
) -> Results:
    """Check the consistency of :class:`scenario.State` containers with the charm_spec metadata."""
    meta = charm_spec.meta
    meta_containers = list(meta.get('containers', {}))
    state_containers = [c.name for c in state.containers]
    all_notices = {notice.id for c in state.containers for notice in c.notices}
    all_checks = {(c.name, check.name) for c in state.containers for check in c.check_infos}
    errors = _duplicates('container', 'name', state_containers)

    # it's fine if you have containers in meta that are not in state.containers (yet), but it's
    # not fine if:
    # - you're processing a Pebble event and that container is not in state.containers or
    #   meta.containers
    if event._is_workload_event:
        evt_container_name = event._path.juju_prefix
        if evt_container_name not in meta_containers:
            errors.append(
                f'the event being processed concerns container {evt_container_name!r}, but a '
                f'container with that name is not declared in the charm metadata',
            )
        if evt_container_name not in state_containers:
            errors.append(
                f'the event being processed concerns container {evt_container_name!r}, but a '
                f"container with that name is not present in the state. It's odd, but "
                f'consistent, if it cannot connect; but it should at least be there.',
            )
        # - you're processing a Notice event and that notice is not in any of the containers
        if event._notice and event._notice.id not in all_notices:
            errors.append(
                f'the event being processed concerns notice {event._notice!r}, but that '
                'notice is not in any of the containers present in the state.',
            )
        # - you're processing a Check event and that check is not in the check's container
        if event._check_info and (evt_container_name, event._check_info.name) not in all_checks:
            errors.append(
                f'the event being processed concerns check {event._check_info.name}, but that '
                f'check is not in the {evt_container_name} container.',
            )

    # - a container in state.containers is not in meta.containers
    if diff := (set(state_containers).difference(set(meta_containers))):
        errors.append(
            f'some containers declared in the state are not specified in metadata. '
            f"That's not possible. "
            f'Missing from metadata: {diff}.',
        )

    # If you have check-infos, then they must match the computed plan.
    for container in state.containers:
        plan = container.plan
        for check in container.check_infos:
            if check.name not in plan.checks:
                if plan.checks:
                    plan_has = f'plan has only checks: {", ".join(plan.checks)}'
                else:
                    plan_has = 'plan has no checks'
                errors.append(
                    f'container {container.name!r} has a check {check.name!r} but the {plan_has}.',
                )
                continue
            plan_check = plan.checks[check.name]
            if check.level != plan_check.level:
                errors.append(
                    f'container {container.name!r} has a check {check.name!r} with a '
                    f"different 'level' ({check.level}) than the plan ({plan_check.level}).",
                )
            # Scenario defaults to None, Pebble defaults to UNSET and collapses to ENABLED.
            check_startup = (
                pebble.CheckStartup.ENABLED
                if check.startup in (None, pebble.CheckStartup.UNSET)
                else check.startup
            )
            plan_startup = (
                pebble.CheckStartup.ENABLED
                if plan_check.startup == pebble.CheckStartup.UNSET
                else plan_check.startup
            )
            if check_startup != plan_startup:
                errors.append(
                    f'container {container.name!r} has a check {check.name!r} with a '
                    f"different 'startup' ({check.startup}) than the plan ({plan_check.startup}).",
                )
            # Scenario and Pebble allow None, collapsing to 3. Pebble also treats a
            # threshold of 0 in the plan as unset.
            check_threshold = 3 if check.threshold is None else check.threshold
            plan_threshold = plan_check.threshold or 3
            if check_threshold != plan_threshold:
                errors.append(
                    f'container {container.name!r} has a check {check.name!r} with a '
                    f"different 'threshold' ({check_threshold}) than the plan "
                    f'({plan_threshold}).',
                )

    return Results(errors, [])


def check_cloudspec_consistency(
    *,
    state: State,
    event: Event,
    charm_spec: _CharmSpec[CharmType],
    juju_version: JujuVersion,
    **_kwargs: Any,
) -> Results:
    """Check the consistency of :attr:`scenario.State.cloud_spec` with the model type."""
    errors: list[str] = []
    warnings: list[str] = []

    if state.model.type == 'kubernetes' and state.model.cloud_spec and juju_version < '3.6.10':
        errors.append(
            'CloudSpec is not available for Kubernetes charms with Juju < 3.6.10. '
            'Set the juju_version to 3.6.10+ or '
            "simulate a machine substrate with: `State(..., model=Model(type='lxd'))`.",
        )

    return Results(errors, warnings)


def check_storedstate_consistency(
    *,
    state: State,
    **_kwargs: Any,
) -> Results:
    """Check the internal consistency of any `StoredState` in the `State`."""
    errors: list[str] = []

    # Attribute names must be unique on each object.
    names: defaultdict[str | None, list[str]] = defaultdict(list)
    for ss in state.stored_states:
        names[ss.owner_path].append(ss.name)
    for owner, owner_names in names.items():
        if len(owner_names) != len(set(owner_names)):
            errors.append(
                f'{owner} has multiple StoredState objects with the same name.',
            )

    # A StoredState with no owner (None or '') is the framework's own, which
    # must have the framework's content. It's much more likely that the
    # owner_path was left out by mistake.
    for ss in state.stored_states:
        if (
            not ss.owner_path
            and ss.name == '_stored'
            and not isinstance(ss.content.get('event_count'), int)
        ):
            errors.append(
                f"{ss} has no owner_path, so it is the framework's own stored state, "
                "but it doesn't have the framework's content. To provide stored state "
                'for the charm, set owner_path to the name of the charm class, '
                "such as owner_path='MyCharm'.",
            )

    # The content must be marshallable.
    for ss in state.stored_states:
        # We don't need the marshalled state, just to know that it can be.
        # This is the same "only simple types" check that ops does.
        try:
            marshal.dumps(ss.content)  # pyright: ignore[reportArgumentType]
        except ValueError:  # ruff: ignore[try-except-in-loop]
            errors.append(
                f'The StoredState object {ss.owner_path}.{ss.name} '
                f'should contain only simple types.',
            )
    return Results(errors, [])

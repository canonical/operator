# Copyright 2023 Canonical Ltd.
# See LICENSE file for licensing details.

from __future__ import annotations

import dataclasses
from typing import Any

import pytest
from scenario._consistency_checker import (
    _config_value_has_type,
    check_consistency,
    check_relation_consistency,
)
from scenario.context import Context
from scenario.errors import InconsistentScenarioError
from scenario.state import (
    _RELATION_EVENTS_SUFFIX,
    CheckInfo,
    CloudCredential,
    CloudSpec,
    Container,
    Event,
    Model,
    Network,
    Notice,
    PeerRelation,
    Relation,
    RelationBase,
    Resource,
    Secret,
    ServiceBehaviour,
    ServiceStart,
    State,
    Storage,
    StoredState,
    SubordinateRelation,
    _CharmSpec,
)

import ops


class MyCharm(ops.CharmBase):
    pass


def assert_inconsistent(
    state: State,
    event: Event,
    charm_spec: _CharmSpec[ops.CharmBase],
    juju_version: str = '3.0',
    unit_id: int = 0,
):
    with pytest.raises(InconsistentScenarioError):
        check_consistency(state, event, charm_spec, juju_version, unit_id)


def assert_consistent(
    state: State,
    event: Event,
    charm_spec: _CharmSpec[ops.CharmBase],
    juju_version: str = '3.0',
    unit_id: int = 0,
):
    check_consistency(state, event, charm_spec, juju_version, unit_id)


def test_base():
    state = State()
    event = Event('update_status')
    spec: _CharmSpec[ops.CharmBase] = _CharmSpec(MyCharm, {})
    assert_consistent(state, event, spec)


def test_charm_spec_is_covariant():
    # _CharmSpec[Subclass] must be assignable where _CharmSpec[CharmBase] is
    # expected, so charm libraries can pass a spec for their own CharmBase
    # subclass into a callable typed against the base class. See #2242.
    def takes_base_spec(spec: _CharmSpec[ops.CharmBase]) -> type[ops.CharmBase]:
        return spec.charm_type

    spec_specific: _CharmSpec[MyCharm] = _CharmSpec(MyCharm, {})
    assert takes_base_spec(spec_specific) is MyCharm


def test_workload_event_without_container():
    assert_inconsistent(
        State(),
        Event('foo-pebble-ready', _container=Container('foo')),
        _CharmSpec(MyCharm, {}),
    )
    assert_consistent(
        State(containers={Container('foo')}),
        Event('foo-pebble-ready', _container=Container('foo')),
        _CharmSpec(MyCharm, {'containers': {'foo': {}}}),
    )
    assert_inconsistent(
        State(),
        Event('foo-pebble-custom-notice', _container=Container('foo')),
        _CharmSpec(MyCharm, {}),
    )
    notice = Notice('example.com/foo')
    container = Container('foo', notices=[notice])
    assert_consistent(
        State(containers={container}),
        Event('foo-pebble-custom-notice', _container=container, _notice=notice),
        _CharmSpec(MyCharm, {'containers': {'foo': {}}}),
    )
    container = Container('foo')
    assert_inconsistent(
        State(containers={container}),
        Event('foo-pebble-custom-notice', _container=container, _notice=notice),
        _CharmSpec(MyCharm, {'containers': {'foo': {}}}),
    )


def test_check_info_container_matches_event():
    check = CheckInfo(
        'http-check',
        level=ops.pebble.CheckLevel.UNSET,
        startup=ops.pebble.CheckStartup.UNSET,
        threshold=3,
    )
    layer = ops.pebble.Layer({'checks': {'http-check': {'override': 'replace', 'threshold': 3}}})
    for event in ('foo-pebble-check-failed', 'foo-pebble-check-recovered'):
        container = Container('foo', check_infos={check}, layers={'base': layer})
        assert_consistent(
            State(containers={container}),
            Event(event, _container=container, _check_info=check),
            _CharmSpec(MyCharm, {'containers': {'foo': {}}}),
        )
        # The check used in the event is missing from the input state.
        container = Container('foo', layers={'base': layer})
        assert_inconsistent(
            State(containers={container}),
            Event(event, _container=container, _check_info=check),
            _CharmSpec(MyCharm, {'containers': {'foo': {}}}),
        )
        # The check is in the wrong container.
        container = Container('bar')
        assert_inconsistent(
            State(containers={Container('foo', check_infos={check}), container}),
            Event(event, _container=container, _check_info=check),
            _CharmSpec(MyCharm, {'containers': {'foo': {}, 'bar': {}}}),
        )
        # The container name contains a hyphen.
        hyphenated_event = event.replace('foo', 'foo-bar')
        container = Container('foo-bar', check_infos={check}, layers={'base': layer})
        assert_consistent(
            State(containers={container}),
            Event(hyphenated_event, _container=container, _check_info=check),
            _CharmSpec(MyCharm, {'containers': {'foo-bar': {}}}),
        )


def test_container_meta_mismatch():
    assert_inconsistent(
        State(containers={Container('bar')}),
        Event('foo'),
        _CharmSpec(MyCharm, {'containers': {'baz': {}}}),
    )
    assert_consistent(
        State(containers={Container('bar')}),
        Event('foo'),
        _CharmSpec(MyCharm, {'containers': {'bar': {}}}),
    )


def test_container_in_state_but_no_container_in_meta():
    assert_inconsistent(
        State(containers={Container('bar')}),
        Event('foo'),
        _CharmSpec(MyCharm, {}),
    )
    assert_consistent(
        State(containers={Container('bar')}),
        Event('foo'),
        _CharmSpec(MyCharm, {'containers': {'bar': {}}}),
    )


def test_container_not_in_state():
    container = Container('bar')
    assert_inconsistent(
        State(),
        Event('bar_pebble_ready', _container=container),
        _CharmSpec(MyCharm, {'containers': {'bar': {}}}),
    )
    assert_consistent(
        State(containers={container}),
        Event('bar_pebble_ready', _container=container),
        _CharmSpec(MyCharm, {'containers': {'bar': {}}}),
    )


def test_evt_bad_container_name():
    assert_inconsistent(
        State(),
        Event('foo-pebble-ready', _container=Container('bar')),
        _CharmSpec(MyCharm, {}),
    )
    assert_consistent(
        State(containers={Container('bar')}),
        Event('bar-pebble-ready', _container=Container('bar')),
        _CharmSpec(MyCharm, {'containers': {'bar': {}}}),
    )


@pytest.mark.parametrize(
    'check,consistent',
    [
        (
            CheckInfo(
                'chk1',
                level=ops.pebble.CheckLevel.READY,
                startup=ops.pebble.CheckStartup.DISABLED,
                threshold=42,
            ),
            True,
        ),
        (
            CheckInfo(
                'chk1',
                level=ops.pebble.CheckLevel.UNSET,
                startup=ops.pebble.CheckStartup.DISABLED,
                threshold=42,
            ),
            False,
        ),
        (
            CheckInfo(
                'chk1',
                level=ops.pebble.CheckLevel.READY,
                startup=ops.pebble.CheckStartup.ENABLED,
                threshold=42,
            ),
            False,
        ),
        (
            CheckInfo(
                'chk1',
                level=ops.pebble.CheckLevel.READY,
                startup=ops.pebble.CheckStartup.DISABLED,
                threshold=3,
            ),
            False,
        ),
        (CheckInfo('chk2'), False),
    ],
)
def test_checkinfo_matches_layer(check: CheckInfo, consistent: bool):
    layer = ops.pebble.Layer({
        'checks': {
            'chk1': {
                'override': 'replace',
                'level': 'ready',
                'startup': 'disabled',
                'threshold': 42,
                'http': {'url': 'http://localhost:5000/version'},
            }
        }
    })
    container = Container('foo', check_infos={check}, layers={'base': layer})
    state = State(containers={container})
    asserter = assert_consistent if consistent else assert_inconsistent
    asserter(
        state,
        Event('foo-pebble-ready', _container=container),
        _CharmSpec(MyCharm, {'containers': {'foo': {}}}),
    )


def test_checkinfo_matches_layer_with_defaults():
    # Pebble fills in default values for attributes the plan omits, so a
    # CheckInfo reporting the Pebble defaults must be considered consistent
    # with a layer that does not specify them. See #2566.
    layer = ops.pebble.Layer({
        'checks': {'chk1': {'override': 'replace', 'exec': {'command': 'echo'}}}
    })
    check = CheckInfo(
        'chk1',
        level=ops.pebble.CheckLevel.UNSET,
        startup=ops.pebble.CheckStartup.ENABLED,
        threshold=3,
    )
    container = Container('foo', check_infos={check}, layers={'base': layer})
    state = State(containers={container})
    assert_consistent(
        state,
        Event('foo-pebble-ready', _container=container),
        _CharmSpec(MyCharm, {'containers': {'foo': {}}}),
    )


@pytest.mark.parametrize('threshold,consistent', [(3, True), (0, False)])
def test_checkinfo_matches_layer_with_zero_threshold(threshold: int, consistent: bool):
    # Pebble treats a threshold of 0 in the plan as unset, so it reports the
    # default of 3 for this check, never 0.
    layer = ops.pebble.Layer({
        'checks': {'chk1': {'override': 'replace', 'threshold': 0, 'exec': {'command': 'echo'}}}
    })
    check = CheckInfo('chk1', startup=ops.pebble.CheckStartup.ENABLED, threshold=threshold)
    container = Container('foo', check_infos={check}, layers={'base': layer})
    asserter = assert_consistent if consistent else assert_inconsistent
    asserter(
        State(containers={container}),
        Event('foo-pebble-ready', _container=container),
        _CharmSpec(MyCharm, {'containers': {'foo': {}}}),
    )


@pytest.mark.parametrize('suffix', sorted(_RELATION_EVENTS_SUFFIX))
def test_evt_bad_relation_name(suffix: str):
    assert_inconsistent(
        State(),
        Event(f'foo{suffix}', _relation=Relation('bar')),
        _CharmSpec(MyCharm, {'requires': {'foo': {'interface': 'xxx'}}}),
    )
    relation = Relation('bar')
    assert_consistent(
        State(relations={relation}),
        Event(f'bar{suffix}', _relation=relation),
        _CharmSpec(MyCharm, {'requires': {'bar': {'interface': 'xxx'}}}),
    )


@pytest.mark.parametrize('suffix', sorted(_RELATION_EVENTS_SUFFIX))
def test_evt_no_relation(suffix: str):
    assert_inconsistent(State(), Event(f'foo{suffix}'), _CharmSpec(MyCharm, {}))
    relation = Relation('bar')
    assert_consistent(
        State(relations={relation}),
        Event(f'bar{suffix}', _relation=relation),
        _CharmSpec(MyCharm, {'requires': {'bar': {'interface': 'xxx'}}}),
    )


def test_config_key_missing_from_meta():
    assert_inconsistent(
        State(config={'foo': True}),
        Event('bar'),
        _CharmSpec(MyCharm, {}),
    )
    assert_consistent(
        State(config={'foo': True}),
        Event('bar'),
        _CharmSpec(MyCharm, {}, config={'options': {'foo': {'type': 'boolean'}}}),
    )


def test_bad_config_option_type():
    assert_inconsistent(
        State(config={'foo': True}),
        Event('bar'),
        _CharmSpec(MyCharm, {}, config={'options': {'foo': {'type': 'string'}}}),
    )
    assert_inconsistent(
        State(config={'foo': True}),
        Event('bar'),
        _CharmSpec(MyCharm, {}, config={'options': {'foo': {}}}),
    )
    assert_consistent(
        State(config={'foo': True}),
        Event('bar'),
        _CharmSpec(MyCharm, {}, config={'options': {'foo': {'type': 'boolean'}}}),
    )


@pytest.mark.parametrize(
    'config_type',
    (
        ('string', 'foo', 1),
        ('int', 1, '1'),
        ('float', 1.0, '1.0'),
        ('boolean', False, 'foo'),
    ),
)
def test_config_types(config_type: tuple[str, Any, Any]):
    type_name, valid_value, invalid_value = config_type
    assert_consistent(
        State(config={'foo': valid_value}),
        Event('bar'),
        _CharmSpec(MyCharm, {}, config={'options': {'foo': {'type': type_name}}}),
    )
    assert_inconsistent(
        State(config={'foo': invalid_value}),
        Event('bar'),
        _CharmSpec(MyCharm, {}, config={'options': {'foo': {'type': type_name}}}),
    )


@pytest.mark.parametrize(
    'type_name,value,consistent',
    [
        # Juju's int doesn't accept a bool, and its float accepts an int.
        ('int', True, False),
        ('int', 1.0, False),
        ('float', 1, True),
        ('float', False, False),
        ('boolean', 1, False),
        ('string', True, False),
    ],
)
def test_config_types_match_juju(type_name: str, value: Any, consistent: bool):
    asserter = assert_consistent if consistent else assert_inconsistent
    asserter(
        State(config={'foo': value}),
        Event('bar'),
        _CharmSpec(MyCharm, {}, config={'options': {'foo': {'type': type_name}}}),
    )


@pytest.mark.parametrize(
    'type_name,value,expected',
    [
        ('string', 'x', True),
        ('string', 1, False),
        ('secret', 'secret:co28kefmp25c77utl3n0', True),
        ('secret', 1, False),
        ('boolean', False, True),
        ('boolean', 0, False),
        ('int', 1, True),
        ('int', True, False),
        ('int', 1.0, False),
        ('float', 1.5, True),
        ('float', 1, True),
        ('float', True, False),
        ('float', '1.5', False),
    ],
)
def test_config_value_has_type(type_name: str, value: object, expected: bool):
    assert _config_value_has_type(value, type_name) is expected


def test_config_value_has_type_unknown_type():
    with pytest.raises(ValueError):
        _config_value_has_type(1, 'unknown')


@pytest.mark.parametrize('juju_version', ('3.4', '3.5', '4.0'))
def test_config_secret(juju_version: str):
    assert_consistent(
        State(config={'foo': 'secret:co28kefmp25c77utl3n0'}),
        Event('bar'),
        _CharmSpec(MyCharm, {}, config={'options': {'foo': {'type': 'secret'}}}),
        juju_version=juju_version,
    )
    assert_inconsistent(
        State(config={'foo': 1}),
        Event('bar'),
        _CharmSpec(MyCharm, {}, config={'options': {'foo': {'type': 'secret'}}}),
        juju_version=juju_version,
    )
    assert_inconsistent(
        State(config={'foo': 'co28kefmp25c77utl3n0'}),
        Event('bar'),
        _CharmSpec(MyCharm, {}, config={'options': {'foo': {'type': 'secret'}}}),
        juju_version=juju_version,
    )
    assert_inconsistent(
        State(config={'foo': 'secret:secret'}),
        Event('bar'),
        _CharmSpec(MyCharm, {}, config={'options': {'foo': {'type': 'secret'}}}),
        juju_version=juju_version,
    )
    assert_inconsistent(
        State(config={'foo': 'secret:co28kefmp25c77utl3n!'}),
        Event('bar'),
        _CharmSpec(MyCharm, {}, config={'options': {'foo': {'type': 'secret'}}}),
        juju_version=juju_version,
    )


@pytest.mark.parametrize('juju_version', ('2.9', '3.3'))
def test_config_secret_old_juju(juju_version: str):
    assert_inconsistent(
        State(config={'foo': 'secret:co28kefmp25c77utl3n0'}),
        Event('bar'),
        _CharmSpec(MyCharm, {}, config={'options': {'foo': {'type': 'secret'}}}),
        juju_version=juju_version,
    )


@pytest.mark.parametrize(
    'juju_version,consistent', [('2.9', False), ('3.0.2', False), ('3.0.3', True)]
)
def test_secret_event_juju_version(juju_version: str, consistent: bool):
    # ops supports secrets from Juju 3.0.3 (see JujuVersion.has_secrets).
    secret = Secret({'a': 'b'})
    args = (
        State(secrets={secret}),
        Event('secret_changed', _secret=secret),
        _CharmSpec(MyCharm, {}),
        juju_version,
    )
    if consistent:
        assert_consistent(*args)
    else:
        assert_inconsistent(*args)


@pytest.mark.parametrize('bad_v', ('1.0', '1.2', '2.35.42', '2.99.99', '2.99', '3.0.2'))
def test_secrets_jujuv_bad(bad_v: str):
    secret = Secret({'a': 'b'})
    assert_inconsistent(
        State(secrets={secret}),
        Event('secret_changed', _secret=secret),
        _CharmSpec(MyCharm, {}),
        bad_v,
    )

    assert_inconsistent(
        State(),
        Event('secret_changed', _secret=secret),
        _CharmSpec(MyCharm, {}),
        bad_v,
    )


@pytest.mark.parametrize('good_v', ('3.0.3', '3.1', '3.33', '4.0', '100.0'))
def test_secrets_jujuv_good(good_v: str):
    secret = Secret({'a': 'b'})
    assert_consistent(
        State(secrets={secret}),
        Event('secret_changed', _secret=secret),
        _CharmSpec(MyCharm, {}),
        good_v,
    )


def test_secret_not_in_state():
    secret = Secret({'a': 'b'})
    assert_inconsistent(
        State(),
        Event('secret_changed', _secret=secret),
        _CharmSpec(MyCharm, {}),
        juju_version='3.0.3',
    )
    assert_consistent(
        State(secrets={secret}),
        Event('secret_changed', _secret=secret),
        _CharmSpec(MyCharm, {}),
        juju_version='3.0.3',
    )


def test_peer_relation_consistency():
    assert_inconsistent(
        State(relations={Relation('foo')}),
        Event('bar'),
        _CharmSpec(MyCharm, {'peers': {'foo': {'interface': 'bar'}}}),
    )
    assert_consistent(
        State(relations={PeerRelation('foo')}),
        Event('bar'),
        _CharmSpec(MyCharm, {'peers': {'foo': {'interface': 'bar'}}}),
    )


def test_duplicate_endpoints_inconsistent():
    assert_inconsistent(
        State(),
        Event('bar'),
        _CharmSpec(
            MyCharm,
            {
                'requires': {'foo': {'interface': 'bar'}},
                'provides': {'foo': {'interface': 'baz'}},
            },
        ),
    )


def test_sub_relation_consistency():
    assert_inconsistent(
        State(relations={Relation('foo')}),
        Event('bar'),
        _CharmSpec(
            MyCharm,
            {'requires': {'foo': {'interface': 'bar', 'scope': 'container'}}},
        ),
    )

    assert_consistent(
        State(relations={SubordinateRelation('foo')}),
        Event('bar'),
        _CharmSpec(
            MyCharm,
            {'requires': {'foo': {'interface': 'bar', 'scope': 'container'}}},
        ),
    )


def test_relation_sub_inconsistent():
    assert_inconsistent(
        State(relations={SubordinateRelation('foo')}),
        Event('bar'),
        _CharmSpec(MyCharm, {'requires': {'foo': {'interface': 'bar'}}}),
    )


def test_relation_not_in_state():
    relation = Relation('foo')
    assert_inconsistent(
        State(),
        Event('foo_relation_changed', _relation=relation),
        _CharmSpec(MyCharm, {'requires': {'foo': {'interface': 'bar'}}}),
    )
    assert_consistent(
        State(relations={relation}),
        Event('foo_relation_changed', _relation=relation),
        _CharmSpec(MyCharm, {'requires': {'foo': {'interface': 'bar'}}}),
    )


def test_relation_changed_remote_unit_zero_is_explicit():
    relation = Relation('foo', remote_units_data={0: {}})
    assert_consistent(
        State(relations={relation}),
        Event('foo_relation_changed', _relation=relation, _relation_remote_unit_id=0),
        _CharmSpec(MyCharm, {'requires': {'foo': {'interface': 'bar'}}}),
    )


def test_relation_changed_without_available_remote_unit_is_inconsistent():
    relation = Relation('foo', remote_units_data={})
    assert_inconsistent(
        State(relations={relation}),
        Event('foo_relation_changed', _relation=relation),
        _CharmSpec(MyCharm, {'requires': {'foo': {'interface': 'bar'}}}),
    )


def _departed_relation_results(relation: RelationBase, departing_unit: int):
    event = Event(
        f'{relation.endpoint}_relation_departed',
        _relation=relation,
        _relation_departed_unit_id=departing_unit,
    )
    meta = {'requires': {'foo': {'interface': 'bar'}}, 'peers': {'peers': {'interface': 'p'}}}
    return check_relation_consistency(
        state=State(relations={relation}),
        event=event,
        charm_spec=_CharmSpec(MyCharm, meta),
        juju_version=ops.JujuVersion('3.6.0'),
        unit_id=0,
    )


@pytest.mark.parametrize('remote_units', [{}, {0: {}, 1: {}}])
def test_relation_departed_uses_the_departing_unit_as_the_remote_unit(
    remote_units: dict[int, dict[str, str]],
):
    # No error for a missing remote unit, and no warning about picking one.
    results = _departed_relation_results(Relation('foo', remote_units_data=remote_units), 2)
    assert results.errors == []
    assert results.warnings == []


def test_peer_relation_departed_by_this_unit_still_needs_a_remote_unit():
    results = _departed_relation_results(PeerRelation('peers'), 0)
    assert results.errors == [
        "'peers_relation_departed' must provide a remote unit. Pass in `remote_unit`."
    ]


def test_action_not_in_meta_inconsistent():
    ctx = Context(MyCharm, meta={'name': 'foo'}, actions={'foo': {}})
    assert_inconsistent(
        State(),
        ctx.on.action('foo', params={'bar': 'baz'}),
        _CharmSpec(MyCharm, meta={}, actions={}),
    )


def test_action_meta_type_inconsistent():
    ctx = Context(MyCharm, meta={'name': 'foo'}, actions={'foo': {}})
    assert_inconsistent(
        State(),
        ctx.on.action('foo', params={'bar': 'baz'}),
        _CharmSpec(MyCharm, meta={}, actions={'foo': {'params': {'bar': {'type': 'zabazaba'}}}}),
    )

    assert_inconsistent(
        State(),
        ctx.on.action('foo', params={'bar': 'baz'}),
        _CharmSpec(MyCharm, meta={}, actions={'foo': {'params': {'bar': {}}}}),
    )

    # In Juju 4, an action without additionalProperties rejects undeclared params.
    assert_inconsistent(
        State(),
        ctx.on.action('foo', params={'bar': 'baz'}),
        _CharmSpec(MyCharm, meta={}, actions={'foo': None}),
        juju_version='4.0',
    )


def test_action_name():
    ctx = Context(MyCharm, meta={'name': 'foo'}, actions={'foo': {}})

    assert_consistent(
        State(),
        ctx.on.action('foo', params={'bar': 'baz'}),
        _CharmSpec(MyCharm, meta={}, actions={'foo': {'params': {'bar': {'type': 'string'}}}}),
    )

    assert_consistent(
        State(),
        ctx.on.action('foo', params={}),
        _CharmSpec(MyCharm, meta={}, actions={'foo': None}),
    )

    assert_inconsistent(
        State(),
        Event('box_action', _action=ctx.on.action('foo', params={'bar': 'baz'})),
        _CharmSpec(MyCharm, meta={}, actions={'foo': {}}),
    )


_ACTION_TYPE_CHECKS = [
    ('string', 'baz', None),
    ('boolean', True, 'baz'),
    ('integer', 42, 1.5),
    ('number', 28.8, 'baz'),
    ('array', ['a', 'b', 'c'], 1.5),  # A string is an acceptable array.
    ('object', {'k': 'v'}, 'baz'),
]


@pytest.mark.parametrize('ptype,good,bad', _ACTION_TYPE_CHECKS)
def test_action_params_type(ptype: str, good: Any, bad: Any):
    ctx = Context(MyCharm, meta={'name': 'foo'}, actions={'foo': {}})
    assert_consistent(
        State(),
        ctx.on.action('foo', params={'bar': good}),
        _CharmSpec(MyCharm, meta={}, actions={'foo': {'params': {'bar': {'type': ptype}}}}),
    )
    if bad is not None:
        assert_inconsistent(
            State(),
            ctx.on.action('foo', params={'bar': bad}),
            _CharmSpec(MyCharm, meta={}, actions={'foo': {'params': {'bar': {'type': ptype}}}}),
        )


def test_action_params_type_list():
    # JSON schema allows a list of types.
    ctx = Context(MyCharm, meta={'name': 'foo'}, actions={'foo': {}})
    spec = _CharmSpec(
        MyCharm, meta={}, actions={'foo': {'params': {'bar': {'type': ['string', 'null']}}}}
    )
    assert_consistent(State(), ctx.on.action('foo', params={'bar': 'baz'}), spec)
    assert_consistent(State(), ctx.on.action('foo', params={'bar': None}), spec)
    assert_inconsistent(State(), ctx.on.action('foo', params={'bar': 42}), spec)


@pytest.mark.parametrize('type_', [['string', 'bogus'], 'bogus', [['string']]])
def test_action_params_unknown_type_is_not_missing(type_: Any):
    ctx = Context(MyCharm, meta={'name': 'foo'}, actions={'foo': {}})
    spec = _CharmSpec(MyCharm, meta={}, actions={'foo': {'params': {'bar': {'type': type_}}}})
    with pytest.raises(InconsistentScenarioError) as excinfo:
        check_consistency(State(), ctx.on.action('foo', params={'bar': 'baz'}), spec, '3.0', 0)
    assert 'unknown data type declared' in str(excinfo.value)
    assert 'missing from action specification' not in str(excinfo.value)


def test_action_params_unknown_type_not_passed_is_consistent():
    ctx = Context(MyCharm, meta={'name': 'foo'}, actions={'foo': {}})
    spec = _CharmSpec(MyCharm, meta={}, actions={'foo': {'params': {'bar': {'type': 'bogus'}}}})
    assert_consistent(State(), ctx.on.action('foo'), spec)


def test_action_params_no_type_is_not_missing():
    ctx = Context(MyCharm, meta={'name': 'foo'}, actions={'foo': {}})
    spec = _CharmSpec(MyCharm, meta={}, actions={'foo': {'params': {'bar': {}}}})
    with pytest.raises(InconsistentScenarioError) as excinfo:
        check_consistency(State(), ctx.on.action('foo', params={'bar': 'baz'}), spec, '3.0', 0)
    assert 'has no type' in str(excinfo.value)
    assert 'missing from action specification' not in str(excinfo.value)


@pytest.mark.parametrize(
    'juju_version,additional_properties',
    [
        ('3.6', True),
        ('3.6', None),
        ('4.0', True),
    ],
)
def test_action_params_not_declared_allowed(
    juju_version: str,
    additional_properties: bool | None,
):
    action_spec: dict[str, Any] = {'params': {}}
    if additional_properties is not None:
        action_spec['additionalProperties'] = additional_properties
    ctx = Context(MyCharm, meta={'name': 'foo'}, actions={'foo': {}})
    spec = _CharmSpec(MyCharm, meta={}, actions={'foo': action_spec})
    event = ctx.on.action('foo', params={'bar': 'baz'})
    assert_consistent(State(), event, spec, juju_version=juju_version)


@pytest.mark.parametrize(
    'juju_version,additional_properties',
    [
        ('3.6', False),
        ('4.0', False),
        ('4.0', None),
    ],
)
def test_action_params_not_declared_rejected(
    juju_version: str, additional_properties: bool | None
):
    action_spec: dict[str, Any] = {'params': {}}
    if additional_properties is not None:
        action_spec['additionalProperties'] = additional_properties
    ctx = Context(MyCharm, meta={'name': 'foo'}, actions={'foo': {}})
    spec = _CharmSpec(MyCharm, meta={}, actions={'foo': action_spec})
    event = ctx.on.action('foo', params={'bar': 'baz'})
    with pytest.raises(InconsistentScenarioError, match='missing from action specification'):
        check_consistency(State(), event, spec, juju_version, 0)


@pytest.mark.parametrize(
    'env_version,juju_version,consistent',
    [('4.0', '3.6', True), ('3.6', '4.0', False)],
)
def test_action_params_not_declared_uses_the_context_juju_version(
    monkeypatch: pytest.MonkeyPatch, env_version: str, juju_version: str, consistent: bool
):
    # The default for additionalProperties comes from the Juju version the
    # test runs under, not from the test runner's JUJU_VERSION.
    monkeypatch.setenv('JUJU_VERSION', env_version)
    ctx = Context(MyCharm, meta={'name': 'foo'}, actions={'foo': {}})
    spec = _CharmSpec(MyCharm, meta={}, actions={'foo': {'params': {}}})
    event = ctx.on.action('foo', params={'bar': 'baz'})
    asserter = assert_consistent if consistent else assert_inconsistent
    asserter(State(), event, spec, juju_version=juju_version)


@pytest.mark.parametrize(
    'param_type,value,consistent',
    [
        # JSON Schema's integer and number don't accept a boolean.
        ('integer', True, False),
        ('number', False, False),
        ('integer', 1, True),
        ('number', 1.5, True),
        (['integer', 'boolean'], True, True),
        ('boolean', True, True),
    ],
)
def test_action_param_bool_is_not_a_number(param_type: Any, value: Any, consistent: bool):
    ctx = Context(MyCharm, meta={'name': 'foo'}, actions={'foo': {}})
    spec = _CharmSpec(MyCharm, meta={}, actions={'foo': {'params': {'bar': {'type': param_type}}}})
    event = ctx.on.action('foo', params={'bar': value})
    asserter = assert_consistent if consistent else assert_inconsistent
    asserter(State(), event, spec)


@pytest.mark.parametrize('juju_version', ['3.6-beta1', '3.6.9.1', '4.0-rc2'])
def test_tagged_juju_version(juju_version: str):
    assert_consistent(
        State(),
        Event('start'),
        _CharmSpec(MyCharm, meta={'name': 'foo'}),
        juju_version=juju_version,
    )


@pytest.mark.parametrize('juju_version', ['4', 'banana'])
def test_invalid_juju_version(juju_version: str):
    with pytest.raises(RuntimeError, match=f'"{juju_version}" is not a valid Juju version'):
        check_consistency(
            State(),
            Event('start'),
            _CharmSpec(MyCharm, meta={'name': 'foo'}),
            juju_version,
            0,
        )


def test_skipped_checks_do_not_parse_juju_version(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv('SCENARIO_SKIP_CONSISTENCY_CHECKS', '1')
    check_consistency(
        State(),
        Event('start'),
        _CharmSpec(MyCharm, meta={'name': 'foo'}),
        'banana',
        0,
    )


def test_juju_version_tag_is_earlier_than_release():
    # The number in the tag is not a patch version: this is before 3.6.0.
    cloud_spec = CloudSpec(name='localhost', type='k8s')
    assert_inconsistent(
        State(model=Model(name='k8s-model', type='kubernetes', cloud_spec=cloud_spec)),
        Event('start'),
        _CharmSpec(MyCharm, meta={'name': 'foo'}),
        juju_version='3.6-rc12',
    )


def test_duplicate_relation_ids():
    assert_inconsistent(
        State(relations={Relation('foo', id=1), Relation('bar', id=1)}),
        Event('start'),
        _CharmSpec(
            MyCharm,
            meta={'requires': {'foo': {'interface': 'foo'}, 'bar': {'interface': 'bar'}}},
        ),
    )


def test_duplicate_container_names():
    meta: dict[str, Any] = {'name': 'foo', 'containers': {'bar': {}}}
    assert_inconsistent(
        State(containers={Container('bar'), Container('bar', can_connect=True)}),
        Event('start'),
        _CharmSpec(MyCharm, meta=meta),
    )
    # Identical containers collapse to one, so there is no duplicate.
    assert_consistent(
        State(containers={Container('bar'), Container('bar')}),
        Event('start'),
        _CharmSpec(MyCharm, meta=meta),
    )
    # Three containers sharing a name are reported once, with the count.
    with pytest.raises(InconsistentScenarioError) as exc_info:
        check_consistency(
            State(
                containers={
                    Container('bar'),
                    Container('bar', can_connect=True),
                    Container('bar', layers={'base': ops.pebble.Layer()}),
                }
            ),
            Event('start'),
            _CharmSpec(MyCharm, meta=meta),
            '3.0',
            0,
        )
    assert str(exc_info.value).count("container in State: name 'bar'") == 1
    assert 'appears 3 times' in str(exc_info.value)


def test_duplicate_service_behaviours():
    meta: dict[str, Any] = {'name': 'foo', 'containers': {'bar': {}, 'baz': {}}}
    assert_inconsistent(
        State(
            containers={
                Container(
                    'bar',
                    service_behaviours={
                        ServiceBehaviour('svc'),
                        ServiceBehaviour('svc', start=ServiceStart.FAILS),
                    },
                )
            }
        ),
        Event('start'),
        _CharmSpec(MyCharm, meta=meta),
    )
    # Identical behaviours collapse to one, so there is no duplicate.
    assert_consistent(
        State(
            containers={
                Container(
                    'bar',
                    service_behaviours={ServiceBehaviour('svc'), ServiceBehaviour('svc')},
                )
            }
        ),
        Event('start'),
        _CharmSpec(MyCharm, meta=meta),
    )
    # The same service can have a behaviour in each of two containers.
    behaviour = ServiceBehaviour('svc', start=ServiceStart.FAILS)
    assert_consistent(
        State(
            containers={
                Container('bar', service_behaviours={behaviour, ServiceBehaviour('other')}),
                Container('baz', service_behaviours={behaviour}),
            }
        ),
        Event('start'),
        _CharmSpec(MyCharm, meta=meta),
    )


def test_duplicate_network_bindings():
    assert_inconsistent(
        State(networks={Network('foo'), Network('foo', ingress_addresses=['192.0.2.1'])}),
        Event('start'),
        _CharmSpec(MyCharm, meta={'name': 'foo', 'extra-bindings': {'foo': {}}}),
    )


def test_duplicate_secret_ids():
    assert_inconsistent(
        State(secrets={Secret({'a': 'b'}, id='x'), Secret({'c': 'd'}, id='x')}),
        Event('start'),
        _CharmSpec(MyCharm, meta={'name': 'foo'}),
    )


def test_duplicate_resource_names():
    meta = {'name': 'foo', 'resources': {'bar': {'type': 'file'}}}
    assert_inconsistent(
        State(resources={Resource(name='bar', path='/a'), Resource(name='bar', path='/b')}),
        Event('start'),
        _CharmSpec(MyCharm, meta=meta),
    )


def test_relation_without_endpoint():
    assert_inconsistent(
        State(relations={Relation('foo', id=1), Relation('bar', id=1)}),
        Event('start'),
        _CharmSpec(MyCharm, meta={'name': 'charlemagne'}),
    )

    assert_consistent(
        State(relations={Relation('foo', id=1), Relation('bar', id=2)}),
        Event('start'),
        _CharmSpec(
            MyCharm,
            meta={'requires': {'foo': {'interface': 'foo'}, 'bar': {'interface': 'bar'}}},
        ),
    )


def test_storage_event():
    storage = Storage('foo')
    assert_inconsistent(
        State(storages={storage}),
        Event('foo-storage-attached'),
        _CharmSpec(MyCharm, meta={'name': 'rupert'}),
    )
    assert_inconsistent(
        State(storages={storage}),
        Event('foo-storage-attached'),
        _CharmSpec(MyCharm, meta={'name': 'rupert', 'storage': {'foo': {'type': 'filesystem'}}}),
    )


def test_storage_states():
    storage1 = Storage('foo', index=1)
    storage2 = Storage('foo', index=1)

    assert_inconsistent(
        State(storages={storage1, storage2}),
        Event('start'),
        _CharmSpec(MyCharm, meta={'name': 'everett'}),
    )
    assert_consistent(
        State(storages={storage1, dataclasses.replace(storage2, index=2)}),
        Event('start'),
        _CharmSpec(MyCharm, meta={'name': 'frank', 'storage': {'foo': {'type': 'filesystem'}}}),
    )
    assert_consistent(
        State(storages={storage1, dataclasses.replace(storage2, name='marx')}),
        Event('start'),
        _CharmSpec(
            MyCharm,
            meta={
                'name': 'engels',
                'storage': {
                    'foo': {'type': 'filesystem'},
                    'marx': {'type': 'filesystem'},
                },
            },
        ),
    )


def test_storage_not_in_state():
    storage = Storage('foo')
    assert_inconsistent(
        State(),
        Event('foo_storage_attached', _storage=storage),
        _CharmSpec(
            MyCharm,
            meta={'name': 'sam', 'storage': {'foo': {'type': 'filesystem'}}},
        ),
    )
    assert_consistent(
        State(storages=[storage]),
        Event('foo_storage_attached', _storage=storage),
        _CharmSpec(
            MyCharm,
            meta={'name': 'sam', 'storage': {'foo': {'type': 'filesystem'}}},
        ),
    )


def test_resource_states():
    # happy path
    assert_consistent(
        State(resources={Resource(name='foo', path='/foo/bar.yaml')}),
        Event('start'),
        _CharmSpec(
            MyCharm,
            meta={'name': 'yamlman', 'resources': {'foo': {'type': 'oci-image'}}},
        ),
    )

    # no resources in state but some in meta: OK. Not realistic wrt juju but fine for testing
    assert_consistent(
        State(),
        Event('start'),
        _CharmSpec(
            MyCharm,
            meta={'name': 'yamlman', 'resources': {'foo': {'type': 'oci-image'}}},
        ),
    )

    # resource not defined in meta
    assert_inconsistent(
        State(resources={Resource(name='bar', path='/foo/bar.yaml')}),
        Event('start'),
        _CharmSpec(
            MyCharm,
            meta={'name': 'yamlman', 'resources': {'foo': {'type': 'oci-image'}}},
        ),
    )

    assert_inconsistent(
        State(resources={Resource(name='bar', path='/foo/bar.yaml')}),
        Event('start'),
        _CharmSpec(
            MyCharm,
            meta={'name': 'yamlman'},
        ),
    )


def test_networks_consistency():
    assert_inconsistent(
        State(networks={Network('foo')}),
        Event('start'),
        _CharmSpec(
            MyCharm,
            meta={'name': 'wonky'},
        ),
    )

    assert_inconsistent(
        State(networks={Network('foo')}),
        Event('start'),
        _CharmSpec(
            MyCharm,
            meta={
                'name': 'pinky',
                'extra-bindings': {'foo': {}},
                'requires': {'foo': {'interface': 'bar'}},
            },
        ),
    )

    assert_consistent(
        State(networks={Network('foo')}),
        Event('start'),
        _CharmSpec(
            MyCharm,
            meta={
                'name': 'pinky',
                'extra-bindings': {'foo': {}},
                'requires': {'bar': {'interface': 'bar'}},
            },
        ),
    )

    # Juju binds every relation endpoint, including container-scoped ones.
    assert_consistent(
        State(networks={Network('foo')}),
        Event('start'),
        _CharmSpec(
            MyCharm,
            meta={
                'name': 'sub',
                'subordinate': True,
                'requires': {'foo': {'interface': 'bar', 'scope': 'container'}},
            },
        ),
    )


def test_cloudspec_consistency():
    cloud_spec = CloudSpec(
        name='localhost',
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

    assert_consistent(
        State(model=Model(name='lxd-model', type='lxd', cloud_spec=cloud_spec)),
        Event('start'),
        _CharmSpec(
            MyCharm,
            meta={'name': 'MyVMCharm'},
        ),
    )

    # CloudSpec on k8s is inconsistent with Juju < 3.6.10.
    assert_inconsistent(
        State(model=Model(name='k8s-model', type='kubernetes', cloud_spec=cloud_spec)),
        Event('start'),
        _CharmSpec(
            MyCharm,
            meta={'name': 'MyK8sCharm'},
        ),
        juju_version='3.6.9',
    )

    # CloudSpec on k8s is consistent with Juju >= 3.6.10.
    assert_consistent(
        State(model=Model(name='k8s-model', type='kubernetes', cloud_spec=cloud_spec)),
        Event('start'),
        _CharmSpec(
            MyCharm,
            meta={'name': 'MyK8sCharm'},
        ),
        juju_version='3.6.10',
    )


def test_storedstate_consistency():
    assert_consistent(
        State(
            stored_states={
                StoredState(content={'event_count': 1, 'foo': 'bar'}),
                StoredState(name='my_stored_state', content={'foo': 1}),
                StoredState(owner_path='MyCharmLib', content={'foo': None}),
                StoredState(owner_path='OtherCharmLib', content={'foo': (1, 2, 3)}),
            }
        ),
        Event('start'),
        _CharmSpec(
            MyCharm,
            meta={
                'name': 'foo',
            },
        ),
    )
    assert_inconsistent(
        State(
            stored_states={
                StoredState(owner_path=None, content={'secret': Secret({'key': 'value'})})
            }
        ),
        Event('start'),
        _CharmSpec(
            MyCharm,
            meta={
                'name': 'foo',
            },
        ),
    )
    # No owner_path means the framework's own stored state, which this isn't.
    assert_inconsistent(
        State(stored_states={StoredState(content={'foo': 'bar'})}),
        Event('start'),
        _CharmSpec(MyCharm, meta={'name': 'foo'}),
    )


@pytest.mark.parametrize('owner_path', [None, ''])
@pytest.mark.parametrize('content', [{'foo': 'bar'}, {'event_count': None}, {'event_count': '1'}])
def test_storedstate_framework_content(owner_path: str | None, content: dict[str, Any]):
    assert_inconsistent(
        State(stored_states={StoredState(owner_path=owner_path, content=content)}),
        Event('start'),
        _CharmSpec(MyCharm, meta={'name': 'foo'}),
    )


@pytest.mark.parametrize('unit_id', (0, 1, 42))
def test_own_unit_in_peers_data_consistency(unit_id: int):
    assert_consistent(
        State(relations={PeerRelation('foo', peers_data={unit_id + 1: {'foo': 'bar'}})}),
        Event('start'),
        _CharmSpec(MyCharm, {'peers': {'foo': {'interface': 'bar'}}}),
        unit_id=unit_id,
    )
    assert_inconsistent(
        State(
            relations={
                PeerRelation(
                    'foo', peers_data={unit_id: {'foo': 'bar'}, unit_id + 1: {'foo': 'baz'}}
                )
            }
        ),
        Event('start'),
        _CharmSpec(MyCharm, {'peers': {'foo': {'interface': 'bar'}}}),
        unit_id=unit_id,
    )

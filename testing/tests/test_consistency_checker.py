from __future__ import annotations

import dataclasses
from typing import Any

import pytest
import ops

from scenario._consistency_checker import check_consistency
from scenario.context import Context
from scenario.errors import InconsistentScenarioError
from scenario.state import (
    _RELATION_EVENTS_SUFFIX,
    CheckInfo,
    CloudCredential,
    CloudSpec,
    Container,
    Model,
    Network,
    Notice,
    PeerRelation,
    Relation,
    Resource,
    Secret,
    State,
    Storage,
    StoredState,
    SubordinateRelation,
    _CharmSpec,
    _Event,
)


class MyCharm(ops.CharmBase):
    pass


def assert_inconsistent(
    state: 'State',
    event: '_Event',
    charm_spec: '_CharmSpec',
    juju_version='3.0',
    unit_id=0,
):
    with pytest.raises(InconsistentScenarioError):
        check_consistency(state, event, charm_spec, juju_version, unit_id)


def assert_consistent(
    state: 'State',
    event: '_Event',
    charm_spec: '_CharmSpec',
    juju_version='3.0',
    unit_id=0,
):
    check_consistency(state, event, charm_spec, juju_version, unit_id)


def test_base():
    state = State()
    event = _Event('update_status')
    spec = _CharmSpec(MyCharm, {})
    assert_consistent(state, event, spec)


def test_workload_event_without_container():
    assert_inconsistent(
        State(),
        _Event('foo-pebble-ready', container=Container('foo')),
        _CharmSpec(MyCharm, {}),
    )
    assert_consistent(
        State(containers={Container('foo')}),
        _Event('foo-pebble-ready', container=Container('foo')),
        _CharmSpec(MyCharm, {'containers': {'foo': {}}}),
    )
    assert_inconsistent(
        State(),
        _Event('foo-pebble-custom-notice', container=Container('foo')),
        _CharmSpec(MyCharm, {}),
    )
    notice = Notice('example.com/foo')
    assert_consistent(
        State(containers={Container('foo', notices=[notice])}),
        _Event('foo-pebble-custom-notice', container=Container('foo'), notice=notice),
        _CharmSpec(MyCharm, {'containers': {'foo': {}}}),
    )
    assert_inconsistent(
        State(containers={Container('foo')}),
        _Event('foo-pebble-custom-notice', container=Container('foo'), notice=notice),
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
        assert_consistent(
            State(containers={Container('foo', check_infos={check}, layers={'base': layer})}),
            _Event(event, container=Container('foo'), check_info=check),
            _CharmSpec(MyCharm, {'containers': {'foo': {}}}),
        )
        # The check used in the event is missing from the input state.
        assert_inconsistent(
            State(containers={Container('foo', layers={'base': layer})}),
            _Event(event, container=Container('foo'), check_info=check),
            _CharmSpec(MyCharm, {'containers': {'foo': {}}}),
        )
        # The check is in the wrong container.
        assert_inconsistent(
            State(containers={Container('foo', check_infos={check}), Container('bar')}),
            _Event(event, container=Container('bar'), check_info=check),
            _CharmSpec(MyCharm, {'containers': {'foo': {}, 'bar': {}}}),
        )


def test_container_meta_mismatch():
    assert_inconsistent(
        State(containers={Container('bar')}),
        _Event('foo'),
        _CharmSpec(MyCharm, {'containers': {'baz': {}}}),
    )
    assert_consistent(
        State(containers={Container('bar')}),
        _Event('foo'),
        _CharmSpec(MyCharm, {'containers': {'bar': {}}}),
    )


def test_container_in_state_but_no_container_in_meta():
    assert_inconsistent(
        State(containers={Container('bar')}),
        _Event('foo'),
        _CharmSpec(MyCharm, {}),
    )
    assert_consistent(
        State(containers={Container('bar')}),
        _Event('foo'),
        _CharmSpec(MyCharm, {'containers': {'bar': {}}}),
    )


def test_container_not_in_state():
    container = Container('bar')
    assert_inconsistent(
        State(),
        _Event('bar_pebble_ready', container=container),
        _CharmSpec(MyCharm, {'containers': {'bar': {}}}),
    )
    assert_consistent(
        State(containers={container}),
        _Event('bar_pebble_ready', container=container),
        _CharmSpec(MyCharm, {'containers': {'bar': {}}}),
    )


def test_evt_bad_container_name():
    assert_inconsistent(
        State(),
        _Event('foo-pebble-ready', container=Container('bar')),
        _CharmSpec(MyCharm, {}),
    )
    assert_consistent(
        State(containers={Container('bar')}),
        _Event('bar-pebble-ready', container=Container('bar')),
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
    state = State(containers={Container('foo', check_infos={check}, layers={'base': layer})})
    asserter = assert_consistent if consistent else assert_inconsistent
    asserter(
        state,
        _Event('foo-pebble-ready', container=Container('foo')),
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
    state = State(containers={Container('foo', check_infos={check}, layers={'base': layer})})
    assert_consistent(
        state,
        _Event('foo-pebble-ready', container=Container('foo')),
        _CharmSpec(MyCharm, {'containers': {'foo': {}}}),
    )


@pytest.mark.parametrize('suffix', sorted(_RELATION_EVENTS_SUFFIX))
def test_evt_bad_relation_name(suffix: str):
    assert_inconsistent(
        State(),
        _Event(f'foo{suffix}', relation=Relation('bar')),
        _CharmSpec(MyCharm, {'requires': {'foo': {'interface': 'xxx'}}}),
    )
    relation = Relation('bar')
    assert_consistent(
        State(relations={relation}),
        _Event(f'bar{suffix}', relation=relation),
        _CharmSpec(MyCharm, {'requires': {'bar': {'interface': 'xxx'}}}),
    )


@pytest.mark.parametrize('suffix', sorted(_RELATION_EVENTS_SUFFIX))
def test_evt_no_relation(suffix: str):
    assert_inconsistent(State(), _Event(f'foo{suffix}'), _CharmSpec(MyCharm, {}))
    relation = Relation('bar')
    assert_consistent(
        State(relations={relation}),
        _Event(f'bar{suffix}', relation=relation),
        _CharmSpec(MyCharm, {'requires': {'bar': {'interface': 'xxx'}}}),
    )


def test_config_key_missing_from_meta():
    assert_inconsistent(
        State(config={'foo': True}),
        _Event('bar'),
        _CharmSpec(MyCharm, {}),
    )
    assert_consistent(
        State(config={'foo': True}),
        _Event('bar'),
        _CharmSpec(MyCharm, {}, config={'options': {'foo': {'type': 'boolean'}}}),
    )


def test_bad_config_option_type():
    assert_inconsistent(
        State(config={'foo': True}),
        _Event('bar'),
        _CharmSpec(MyCharm, {}, config={'options': {'foo': {'type': 'string'}}}),
    )
    assert_inconsistent(
        State(config={'foo': True}),
        _Event('bar'),
        _CharmSpec(MyCharm, {}, config={'options': {'foo': {}}}),
    )
    assert_consistent(
        State(config={'foo': True}),
        _Event('bar'),
        _CharmSpec(MyCharm, {}, config={'options': {'foo': {'type': 'boolean'}}}),
    )


@pytest.mark.parametrize(
    'config_type',
    (
        ('string', 'foo', 1),
        ('int', 1, '1'),
        ('float', 1.0, 1),
        ('boolean', False, 'foo'),
    ),
)
def test_config_types(config_type):
    type_name, valid_value, invalid_value = config_type
    assert_consistent(
        State(config={'foo': valid_value}),
        _Event('bar'),
        _CharmSpec(MyCharm, {}, config={'options': {'foo': {'type': type_name}}}),
    )
    assert_inconsistent(
        State(config={'foo': invalid_value}),
        _Event('bar'),
        _CharmSpec(MyCharm, {}, config={'options': {'foo': {'type': type_name}}}),
    )


@pytest.mark.parametrize('juju_version', ('3.4', '3.5', '4.0'))
def test_config_secret(juju_version):
    assert_consistent(
        State(config={'foo': 'secret:co28kefmp25c77utl3n0'}),
        _Event('bar'),
        _CharmSpec(MyCharm, {}, config={'options': {'foo': {'type': 'secret'}}}),
        juju_version=juju_version,
    )
    assert_inconsistent(
        State(config={'foo': 1}),
        _Event('bar'),
        _CharmSpec(MyCharm, {}, config={'options': {'foo': {'type': 'secret'}}}),
    )
    assert_inconsistent(
        State(config={'foo': 'co28kefmp25c77utl3n0'}),
        _Event('bar'),
        _CharmSpec(MyCharm, {}, config={'options': {'foo': {'type': 'secret'}}}),
    )
    assert_inconsistent(
        State(config={'foo': 'secret:secret'}),
        _Event('bar'),
        _CharmSpec(MyCharm, {}, config={'options': {'foo': {'type': 'secret'}}}),
    )
    assert_inconsistent(
        State(config={'foo': 'secret:co28kefmp25c77utl3n!'}),
        _Event('bar'),
        _CharmSpec(MyCharm, {}, config={'options': {'foo': {'type': 'secret'}}}),
    )


@pytest.mark.parametrize('juju_version', ('2.9', '3.3'))
def test_config_secret_old_juju(juju_version):
    assert_inconsistent(
        State(config={'foo': 'secret:co28kefmp25c77utl3n0'}),
        _Event('bar'),
        _CharmSpec(MyCharm, {}, config={'options': {'foo': {'type': 'secret'}}}),
        juju_version=juju_version,
    )


@pytest.mark.skip(
    "The right exception is raised but pytest.raises doesn't catch it - figure this out!"
)
@pytest.mark.parametrize('bad_v', ('1.0', '0', '1.2', '2.35.42', '2.99.99', '2.99'))
def test_secrets_jujuv_bad(bad_v):
    secret = Secret({'a': 'b'})
    assert_inconsistent(
        State(secrets={secret}),
        _Event('bar'),
        _CharmSpec(MyCharm, {}),
        bad_v,
    )
    assert_inconsistent(
        State(secrets={secret}),
        _Event('secret_changed', secret=secret),
        _CharmSpec(MyCharm, {}),
        bad_v,
    )

    assert_inconsistent(
        State(),
        _Event('secret_changed', secret=secret),
        _CharmSpec(MyCharm, {}),
        bad_v,
    )


@pytest.mark.parametrize('good_v', ('3.0', '3.1', '3', '3.33', '4', '100'))
def test_secrets_jujuv_good(good_v):
    assert_consistent(
        State(secrets={Secret({'a': 'b'})}),
        _Event('bar'),
        _CharmSpec(MyCharm, {}),
        good_v,
    )


def test_secret_not_in_state():
    secret = Secret({'a': 'b'})
    assert_inconsistent(
        State(),
        _Event('secret_changed', secret=secret),
        _CharmSpec(MyCharm, {}),
    )
    assert_consistent(
        State(secrets={secret}),
        _Event('secret_changed', secret=secret),
        _CharmSpec(MyCharm, {}),
    )


def test_peer_relation_consistency():
    assert_inconsistent(
        State(relations={Relation('foo')}),
        _Event('bar'),
        _CharmSpec(MyCharm, {'peers': {'foo': {'interface': 'bar'}}}),
    )
    assert_consistent(
        State(relations={PeerRelation('foo')}),
        _Event('bar'),
        _CharmSpec(MyCharm, {'peers': {'foo': {'interface': 'bar'}}}),
    )


def test_duplicate_endpoints_inconsistent():
    assert_inconsistent(
        State(),
        _Event('bar'),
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
        _Event('bar'),
        _CharmSpec(
            MyCharm,
            {'requires': {'foo': {'interface': 'bar', 'scope': 'container'}}},
        ),
    )

    assert_consistent(
        State(relations={SubordinateRelation('foo')}),
        _Event('bar'),
        _CharmSpec(
            MyCharm,
            {'requires': {'foo': {'interface': 'bar', 'scope': 'container'}}},
        ),
    )


def test_relation_sub_inconsistent():
    assert_inconsistent(
        State(relations={SubordinateRelation('foo')}),
        _Event('bar'),
        _CharmSpec(MyCharm, {'requires': {'foo': {'interface': 'bar'}}}),
    )


def test_relation_not_in_state():
    relation = Relation('foo')
    assert_inconsistent(
        State(),
        _Event('foo_relation_changed', relation=relation),
        _CharmSpec(MyCharm, {'requires': {'foo': {'interface': 'bar'}}}),
    )
    assert_consistent(
        State(relations={relation}),
        _Event('foo_relation_changed', relation=relation),
        _CharmSpec(MyCharm, {'requires': {'foo': {'interface': 'bar'}}}),
    )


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

    assert_inconsistent(
        State(),
        ctx.on.action('foo', params={'bar': 'baz'}),
        _CharmSpec(MyCharm, meta={}, actions={'foo': None}),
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
        _Event('box_action', action=ctx.on.action('foo', params={'bar': 'baz'})),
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
def test_action_params_type(ptype, good, bad):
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


def test_action_params_not_declared_is_missing():
    ctx = Context(MyCharm, meta={'name': 'foo'}, actions={'foo': {}})
    spec = _CharmSpec(MyCharm, meta={}, actions={'foo': {'params': {}}})
    with pytest.raises(InconsistentScenarioError, match='missing from action specification'):
        check_consistency(State(), ctx.on.action('foo', params={'bar': 'baz'}), spec, '3.0', 0)


@pytest.mark.parametrize('juju_version', ['3.6-beta1', '3.6.9.1', '4.0-rc2'])
def test_tagged_juju_version(juju_version: str):
    assert_consistent(
        State(),
        _Event('start'),
        _CharmSpec(MyCharm, meta={'name': 'foo'}),
        juju_version=juju_version,
    )


@pytest.mark.parametrize('juju_version', ['4.x', 'banana'])
def test_invalid_juju_version(juju_version: str):
    with pytest.raises(RuntimeError, match=f'"{juju_version}" is not a valid Juju version'):
        check_consistency(
            State(),
            _Event('start'),
            _CharmSpec(MyCharm, meta={'name': 'foo'}),
            juju_version,
            0,
        )


def test_skipped_checks_do_not_parse_juju_version(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv('SCENARIO_SKIP_CONSISTENCY_CHECKS', '1')
    check_consistency(
        State(),
        _Event('start'),
        _CharmSpec(MyCharm, meta={'name': 'foo'}),
        'banana',
        0,
    )


def test_juju_version_tag_is_earlier_than_release():
    # The number in the tag is not a patch version: this is before 3.6.0.
    cloud_spec = CloudSpec(name='localhost', type='k8s')
    assert_inconsistent(
        State(model=Model(name='k8s-model', type='kubernetes', cloud_spec=cloud_spec)),
        _Event('start'),
        _CharmSpec(MyCharm, meta={'name': 'foo'}),
        juju_version='3.6-rc12',
    )


def test_duplicate_relation_ids():
    assert_inconsistent(
        State(relations={Relation('foo', id=1), Relation('bar', id=1)}),
        _Event('start'),
        _CharmSpec(
            MyCharm,
            meta={'requires': {'foo': {'interface': 'foo'}, 'bar': {'interface': 'bar'}}},
        ),
    )


def test_relation_without_endpoint():
    assert_inconsistent(
        State(relations={Relation('foo', id=1), Relation('bar', id=1)}),
        _Event('start'),
        _CharmSpec(MyCharm, meta={'name': 'charlemagne'}),
    )

    assert_consistent(
        State(relations={Relation('foo', id=1), Relation('bar', id=2)}),
        _Event('start'),
        _CharmSpec(
            MyCharm,
            meta={'requires': {'foo': {'interface': 'foo'}, 'bar': {'interface': 'bar'}}},
        ),
    )


def test_storage_event():
    storage = Storage('foo')
    assert_inconsistent(
        State(storages={storage}),
        _Event('foo-storage-attached'),
        _CharmSpec(MyCharm, meta={'name': 'rupert'}),
    )
    assert_inconsistent(
        State(storages={storage}),
        _Event('foo-storage-attached'),
        _CharmSpec(MyCharm, meta={'name': 'rupert', 'storage': {'foo': {'type': 'filesystem'}}}),
    )


def test_storage_states():
    storage1 = Storage('foo', index=1)
    storage2 = Storage('foo', index=1)

    assert_inconsistent(
        State(storages={storage1, storage2}),
        _Event('start'),
        _CharmSpec(MyCharm, meta={'name': 'everett'}),
    )
    assert_consistent(
        State(storages={storage1, dataclasses.replace(storage2, index=2)}),
        _Event('start'),
        _CharmSpec(MyCharm, meta={'name': 'frank', 'storage': {'foo': {'type': 'filesystem'}}}),
    )
    assert_consistent(
        State(storages={storage1, dataclasses.replace(storage2, name='marx')}),
        _Event('start'),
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
        _Event('foo_storage_attached', storage=storage),
        _CharmSpec(
            MyCharm,
            meta={'name': 'sam', 'storage': {'foo': {'type': 'filesystem'}}},
        ),
    )
    assert_consistent(
        State(storages=[storage]),
        _Event('foo_storage_attached', storage=storage),
        _CharmSpec(
            MyCharm,
            meta={'name': 'sam', 'storage': {'foo': {'type': 'filesystem'}}},
        ),
    )


def test_resource_states():
    # happy path
    assert_consistent(
        State(resources={Resource(name='foo', path='/foo/bar.yaml')}),
        _Event('start'),
        _CharmSpec(
            MyCharm,
            meta={'name': 'yamlman', 'resources': {'foo': {'type': 'oci-image'}}},
        ),
    )

    # no resources in state but some in meta: OK. Not realistic wrt juju but fine for testing
    assert_consistent(
        State(),
        _Event('start'),
        _CharmSpec(
            MyCharm,
            meta={'name': 'yamlman', 'resources': {'foo': {'type': 'oci-image'}}},
        ),
    )

    # resource not defined in meta
    assert_inconsistent(
        State(resources={Resource(name='bar', path='/foo/bar.yaml')}),
        _Event('start'),
        _CharmSpec(
            MyCharm,
            meta={'name': 'yamlman', 'resources': {'foo': {'type': 'oci-image'}}},
        ),
    )

    assert_inconsistent(
        State(resources={Resource(name='bar', path='/foo/bar.yaml')}),
        _Event('start'),
        _CharmSpec(
            MyCharm,
            meta={'name': 'yamlman'},
        ),
    )


def test_networks_consistency():
    assert_inconsistent(
        State(networks={Network('foo')}),
        _Event('start'),
        _CharmSpec(
            MyCharm,
            meta={'name': 'wonky'},
        ),
    )

    assert_inconsistent(
        State(networks={Network('foo')}),
        _Event('start'),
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
        _Event('start'),
        _CharmSpec(
            MyCharm,
            meta={
                'name': 'pinky',
                'extra-bindings': {'foo': {}},
                'requires': {'bar': {'interface': 'bar'}},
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
        _Event('start'),
        _CharmSpec(
            MyCharm,
            meta={'name': 'MyVMCharm'},
        ),
    )

    # CloudSpec on k8s is inconsistent with Juju < 3.6.10.
    assert_inconsistent(
        State(model=Model(name='k8s-model', type='kubernetes', cloud_spec=cloud_spec)),
        _Event('start'),
        _CharmSpec(
            MyCharm,
            meta={'name': 'MyK8sCharm'},
        ),
        juju_version='3.6.9',
    )

    # CloudSpec on k8s is consistent with Juju >= 3.6.10.
    assert_consistent(
        State(model=Model(name='k8s-model', type='kubernetes', cloud_spec=cloud_spec)),
        _Event('start'),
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
                StoredState(content={'foo': 'bar'}),
                StoredState(name='my_stored_state', content={'foo': 1}),
                StoredState(owner_path='MyCharmLib', content={'foo': None}),
                StoredState(owner_path='OtherCharmLib', content={'foo': (1, 2, 3)}),
            }
        ),
        _Event('start'),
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
        _Event('start'),
        _CharmSpec(
            MyCharm,
            meta={
                'name': 'foo',
            },
        ),
    )


@pytest.mark.parametrize('unit_id', (0, 1, 42))
def test_own_unit_in_peers_data_consistency(unit_id: int):
    assert_consistent(
        State(relations={PeerRelation('foo', peers_data={unit_id + 1: {'foo': 'bar'}})}),
        _Event('start'),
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
        _Event('start'),
        _CharmSpec(MyCharm, {'peers': {'foo': {'interface': 'bar'}}}),
        unit_id=unit_id,
    )

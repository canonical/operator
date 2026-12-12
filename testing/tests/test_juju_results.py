# Copyright 2026 Canonical Ltd.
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

"""Check that ops.testing does what Juju does.

The hookcmds integration tests (test/integration/test_hookcmds.py) run some of
the test-hookcmds charm's handlers against real Juju, and record what Juju did
in hookcmds_juju_results.json. These tests run the same handlers under
ops.testing, with an equivalent State, and expect the same results.
"""

from __future__ import annotations

import importlib.util
import json
import pathlib
import sys
from collections.abc import Generator
from typing import Any

import pytest

import ops
from ops import testing

_TEST_DIR = pathlib.Path(__file__).parents[2] / 'test'
_JUJU_RESULTS: dict[str, Any] = json.loads(
    (_TEST_DIR / 'integration' / 'hookcmds_juju_results.json').read_text()
)


@pytest.fixture(scope='module')
def charm_type() -> Generator[type[ops.CharmBase]]:
    """The test-hookcmds charm, which the integration tests deploy to Juju."""
    name = 'test_hookcmds_charm'
    source = _TEST_DIR / 'charms' / 'test_hookcmds' / 'src' / 'charm.py'
    spec = importlib.util.spec_from_file_location(name, source)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
        yield module.TestHookcmdsCharm
    finally:
        del sys.modules[name]


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason='ops.testing lets a charm add an application secret when it is not the leader, '
    'or with a label that another secret already has (#2929)',
)
@pytest.mark.parametrize(
    'leader,result', [(True, 'add-app-secrets-leader'), (False, 'add-app-secrets-nonleader')]
)
def test_add_app_secrets(charm_type: type[ops.CharmBase], leader: bool, result: str):
    ctx = testing.Context(charm_type)
    ctx.run(ctx.on.action('add-app-secrets'), testing.State(leader=leader))
    assert ctx.action_results == _JUJU_RESULTS[result]


def test_set_reserved_results(charm_type: type[ops.CharmBase]):
    ctx = testing.Context(charm_type)
    ctx.run(ctx.on.action('set-reserved-results'), testing.State())
    assert ctx.action_results == _JUJU_RESULTS['set-reserved-results']


def test_relation_units_when_scaling_down(charm_type: type[ops.CharmBase]):
    # As in the integration test: test-hookcmds/1 is removed, and then the
    # relation to any-charm (which has one unit).
    peer = testing.PeerRelation('peer', peers_data={1: {}})
    relation = testing.Relation('anycharm', remote_app_name='any-charm', remote_units_data={0: {}})
    ctx = testing.Context(charm_type)
    state = testing.State(relations={peer, relation})
    state = ctx.run(ctx.on.relation_departed(peer, remote_unit=1, departing_unit=1), state)
    relation = state.get_relation(relation.id)
    state = ctx.run(ctx.on.relation_departed(relation, remote_unit=0, departing_unit=0), state)
    state = ctx.run(ctx.on.relation_broken(state.get_relation(relation.id)), state)
    ctx.run(ctx.on.action('get-relation-hooks'), state)
    assert ctx.action_results is not None
    assert json.loads(ctx.action_results['hooks']) == _JUJU_RESULTS['relation-hooks']

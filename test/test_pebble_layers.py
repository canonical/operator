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

from __future__ import annotations

import typing

import pytest

from ops import pebble
from ops._private import pebble_layers


class TestMergeService:
    def test_merge_unknown_fields(self):
        # Each unknown field replaces the one with the same name, and the
        # others are kept.
        base = pebble.Service(
            'svc',
            typing.cast(
                'pebble.ServiceDict',
                {'override': 'replace', 'foo': 'a', 'keep': {'x': 1}, 'swap': [1]},
            ),
        )
        other = pebble.Service(
            'svc',
            typing.cast('pebble.ServiceDict', {'override': 'merge', 'foo': 'b', 'swap': [2]}),
        )
        pebble_layers.merge_service(base, other)
        assert base.to_dict() == {
            'override': 'replace',
            'foo': 'b',
            'keep': {'x': 1},
            'swap': [2],
        }

    def test_merge(self):
        s = pebble.Service(
            'Name 1',
            {
                'summary': 'Sum Mary',
                'description': 'The lazy quick brown',
                'startup': 'enabled',
                'override': 'merge',
                'command': 'echo sum mary',
                'after': ['a1', 'a2'],
                'before': ['b1', 'b2'],
                'requires': ['r1', 'r2'],
                'environment': {'k1': 'v1', 'k2': 'v2'},
                'user': 'bob',
                'user-id': 1000,
                'group': 'staff',
                'group-id': 2000,
                'working-dir': '/working/dir',
                'on-success': 'restart',
                'on-failure': 'ignore',
                'on-check-failure': {'chk1': 'halt'},
                'backoff-delay': '1s',
                'backoff-factor': 4,
                'backoff-limit': '10s',
                'kill-delay': '420s',
            },
        )
        pebble_layers.merge_service(
            s,
            pebble.Service(
                'Name 2',
                {
                    'summary': 'New summary',
                    'description': '',
                    'startup': 'disabled',
                    'override': 'replace',
                    'command': 'echo new',
                    'after': ['a3'],
                    'before': ['b3'],
                    'requires': ['r3'],
                    'environment': {'k3': 'v3'},
                    'user': '',
                    'user-id': 0,
                    'group': 'wheel',
                    'working-dir': '/new/dir',
                    'on-success': 'shutdown',
                    'on-failure': 'restart',
                    'on-check-failure': {'chk2': 'ignore'},
                    'backoff-delay': '2s',
                    'kill-delay': '60s',
                },
            ),
        )
        assert s.name == 'Name 1'
        assert s.summary == 'New summary'
        assert s.description == 'The lazy quick brown'
        assert s.startup == 'disabled'
        # Like Pebble, merging keeps the existing override.
        assert s.override == 'merge'
        assert s.command == 'echo new'
        assert s.after == ['a1', 'a2', 'a3']
        assert s.before == ['b1', 'b2', 'b3']
        assert s.requires == ['r1', 'r2', 'r3']
        assert s.environment == {'k1': 'v1', 'k2': 'v2', 'k3': 'v3'}
        assert s.user == 'bob'
        assert s.user_id == 0
        assert s.group == 'wheel'
        assert s.group_id == 2000
        assert s.working_dir == '/new/dir'
        assert s.on_success == 'shutdown'
        assert s.on_failure == 'restart'
        assert s.on_check_failure == {'chk1': 'halt', 'chk2': 'ignore'}
        assert s.backoff_delay == '2s'
        assert s.backoff_factor == 4
        assert s.backoff_limit == '10s'
        assert s.kill_delay == '60s'


class TestMergeCheck:
    def test_merge_unknown_fields(self):
        base = pebble.Check(
            'chk', typing.cast('pebble.CheckDict', {'override': 'replace', 'keep': 1, 'swap': 'a'})
        )
        other = pebble.Check(
            'chk', typing.cast('pebble.CheckDict', {'override': 'merge', 'swap': 'b', 'new': 'c'})
        )
        pebble_layers.merge_check(base, other)
        assert base.to_dict() == {'override': 'replace', 'keep': 1, 'swap': 'b', 'new': 'c'}

    def test_merge_keeps_level(self):
        base = pebble.Check(
            'chk', {'override': 'replace', 'level': 'alive', 'http': {'url': 'http://a/'}}
        )
        override = pebble.Check('chk', {'override': 'merge', 'period': '5s'})
        pebble_layers.merge_check(base, override)
        assert base.level == pebble.CheckLevel.ALIVE
        assert base.period == '5s'
        # Like Pebble, merging keeps the existing override.
        assert base.override == 'replace'

        override = pebble.Check('chk', {'override': 'merge', 'level': 'ready'})
        pebble_layers.merge_check(base, override)
        assert base.level == pebble.CheckLevel.READY

    def test_merge_exec_zero_ids(self):
        check = pebble.Check(
            'chk',
            {
                'override': 'merge',
                'exec': {'command': 'echo foo', 'user-id': 1000, 'group-id': 2000},
            },
        )
        pebble_layers.merge_check(
            check,
            pebble.Check(
                'chk',
                {
                    'override': 'merge',
                    'exec': {'command': 'echo foo', 'user-id': 0, 'group-id': 0},
                },
            ),
        )
        assert check.exec == {'command': 'echo foo', 'user-id': 0, 'group-id': 0}

        pebble_layers.merge_check(
            check, pebble.Check('chk', {'override': 'merge', 'exec': {'command': 'echo bar'}})
        )
        assert check.exec == {'command': 'echo bar', 'user-id': 0, 'group-id': 0}


class TestMergeLogTarget:
    def test_merge_unknown_fields(self):
        base = pebble.LogTarget(
            'tgt',
            typing.cast('pebble.LogTargetDict', {'override': 'replace', 'keep': 1, 'swap': 'a'}),
        )
        other = pebble.LogTarget(
            'tgt', typing.cast('pebble.LogTargetDict', {'override': 'merge', 'swap': 'b'})
        )
        pebble_layers.merge_log_target(base, other)
        assert base.to_dict() == {'override': 'replace', 'keep': 1, 'swap': 'b'}

    def test_merge_keeps_override(self):
        base = pebble.LogTarget(
            'tgt', {'override': 'replace', 'type': 'loki', 'location': 'http://a/'}
        )
        pebble_layers.merge_log_target(
            base, pebble.LogTarget('tgt', {'override': 'merge', 'services': ['svc']})
        )
        assert base.override == 'replace'
        assert base.services == ['svc']


# Each test links to the part of Pebble's CombineLayers that it matches, in
# https://github.com/canonical/pebble/blob/4765ef090d78ec23da69cff63a0bbf44ba207c22/internals/plan/plan.go
# The links are to the services, and checks and log targets work the same way.
class TestCombineLayers:
    def test_merge(self):
        # Merge into the existing entry, or copy the new one if there isn't one: L738-L743.
        base = pebble.Layer({
            'services': {'s': {'override': 'replace', 'command': 'a', 'environment': {'A': '1'}}},
            'checks': {'c': {'override': 'replace', 'period': '1s', 'exec': {'command': 'a'}}},
            'log-targets': {'t': {'override': 'replace', 'type': 'loki', 'services': ['s']}},
        })
        over = pebble.Layer({
            'services': {
                's': {'override': 'merge', 'environment': {'B': '2'}},
                'new': {'override': 'merge', 'command': 'b'},
            },
            'checks': {'c': {'override': 'merge', 'timeout': '2s'}},
            'log-targets': {'t': {'override': 'merge', 'services': ['new']}},
        })
        combined = pebble_layers.combine_layers([('base', base), ('over', over)])
        assert combined.to_dict() == {
            'services': {
                's': {'override': 'replace', 'command': 'a', 'environment': {'A': '1', 'B': '2'}},
                'new': {'override': 'merge', 'command': 'b'},
            },
            'checks': {
                'c': {
                    'override': 'replace',
                    'period': '1s',
                    'timeout': '2s',
                    'exec': {'command': 'a'},
                },
            },
            'log-targets': {
                't': {'override': 'replace', 'type': 'loki', 'services': ['s', 'new']}
            },
        }

    def test_replace(self):
        # Replace copies the new entry: L744-L745.
        base = pebble.Layer({
            'services': {'s': {'override': 'replace', 'command': 'a', 'user': 'u'}}
        })
        over = pebble.Layer({'services': {'s': {'override': 'replace', 'command': 'b'}}})
        combined = pebble_layers.combine_layers([('base', base), ('over', over)])
        assert combined.services['s'].to_dict() == {'override': 'replace', 'command': 'b'}

    @pytest.mark.parametrize(
        'section,kind',
        [('services', 'service'), ('checks', 'check'), ('log-targets', 'log target')],
    )
    @pytest.mark.parametrize(
        'override,error',
        [
            # L746-L750.
            ('', 'layer "over" must define "override" for'),
            # L751-L755.
            ('blah', 'layer "over" has invalid "override" value for'),
        ],
    )
    def test_check_override(self, section: str, kind: str, override: str, error: str):
        layer = pebble.Layer(
            typing.cast('pebble.LayerDict', {section: {'x': {'override': override}}})
        )
        layers = [('base', pebble.Layer()), ('over', layer)]
        with pytest.raises(ValueError, match=f'^{error} {kind} "x"$'):
            pebble_layers.combine_layers(layers, check_override=True)
        # Without the check, as for the layers in a Scenario State, the entry replaces.
        combined = pebble_layers.combine_layers(layers)
        entries = {
            'services': combined.services,
            'checks': combined.checks,
            'log-targets': combined.log_targets,
        }
        assert entries[section]['x'].override == override

    @pytest.mark.parametrize('threshold', [None, 0, 5])
    def test_no_defaults(self, threshold: int | None):
        # Pebble fills in defaults here (L806-L839), including a check threshold of 3 that appears
        # in the plan. combine_layers deliberately doesn't, so that charm tests comparing the plan
        # with their layers keep passing.
        check: pebble.CheckDict = {'override': 'replace', 'exec': {'command': 'a'}}
        if threshold is not None:
            check['threshold'] = threshold
        service: pebble.ServiceDict = {'override': 'replace', 'command': 'a'}
        layer = pebble.Layer({'services': {'s': service}, 'checks': {'c': check}})
        combined = pebble_layers.combine_layers([('base', layer)])
        assert combined.checks['c'].threshold == threshold
        assert combined == layer

    def test_summary_and_description(self):
        # These come from the last layer: L732-L734.
        first = pebble.Layer({'summary': 'first', 'description': 'first layer'})
        last = pebble.Layer({'summary': 'last'})
        combined = pebble_layers.combine_layers([('first', first), ('last', last)])
        assert combined.summary == 'last'
        assert combined.description == ''

    def test_unknown_sections(self):
        # Each entry of a section we don't model replaces the entry with the same name, and
        # any other value replaces the existing one.
        base = pebble.Layer(
            typing.cast(
                'pebble.LayerDict',
                {'foos': {'a': {'x': 1}, 'b': {'x': 2}}, 'bar': 1, 'baz': [1]},
            )
        )
        over = pebble.Layer(typing.cast('pebble.LayerDict', {'foos': {'b': {'x': 3}}, 'baz': [2]}))
        base_dict, over_dict = base.to_dict(), over.to_dict()
        combined = pebble_layers.combine_layers([('base', base), ('over', over)])
        assert combined.to_dict() == {
            'foos': {'a': {'x': 1}, 'b': {'x': 3}},
            'bar': 1,
            'baz': [2],
        }
        assert base.to_dict() == base_dict
        assert over.to_dict() == over_dict

    def test_layers_not_changed(self):
        # Pebble only changes its copies of the entries.
        base = pebble.Layer({
            'services': {'s': {'override': 'replace', 'after': ['a']}},
            'checks': {'c': {'override': 'replace', 'exec': {'command': 'a'}}},
        })
        over = pebble.Layer({'services': {'s': {'override': 'merge', 'after': ['b']}}})
        base_dict, over_dict = base.to_dict(), over.to_dict()
        combined = pebble_layers.combine_layers([('base', base), ('over', over)])
        assert combined.services['s'].after == ['a', 'b']
        assert base.to_dict() == base_dict
        assert over.to_dict() == over_dict
        # Combining the same layers again gives the same result.
        assert pebble_layers.combine_layers([('base', base), ('over', over)]) == combined

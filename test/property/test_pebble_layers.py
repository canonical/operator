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

"""Hypothesis property-based tests for combining Pebble layers.

Pebble builds its plan by combining layers in order: an entry with
``override: replace`` replaces any earlier entry of the same name, and one with
``override: merge`` is merged field by field into it (scalars from the later
layer win, lists are appended, maps are updated). ``ops.testing`` and Harness
both use a Python version of that, in ``ops/_private/pebble_layers.py``. These
tests go through ``ops.testing``, because Harness is deprecated.

The oracle here is ``_combine``, a plain-dict port of the merge rules in Pebble's
``CombineLayers`` (``internals/plan/plan.go``). The tests generate stacks of
layers that reuse a few names, so that merges and replaces overlap, and check
that each way ops combines them follows those rules, and that the layers
themselves survive a YAML round trip.

The tests only cover the merge rules. Pebble's plan also differs from the one in
``ops.testing`` in these ways, which ``_combine`` leaves out too:

* Pebble fills in defaults, such as a check ``threshold`` of 3. The testing
  backends deliberately leave these unset, so that charm tests can compare the
  plan with the layers they added.
* Pebble rewrites durations in Go's format, so ``2m`` becomes ``2m0s``.
* Pebble caps a check's ``timeout`` at its ``period`` (10 seconds if that isn't
  set), even when the layer sets the ``timeout``.
* Pebble stores the result of each ``combine=True`` call with the defaults and
  caps applied, so they carry into later merges. For example, a combined layer
  that doesn't set a ``threshold`` gets 3, which then replaces the ``threshold``
  from a lower layer.
"""

from __future__ import annotations

import copy
from collections.abc import Callable, Sequence
from typing import Any, cast

import yaml
from hypothesis import example, given
from hypothesis import strategies as st

import ops
from ops import pebble, testing

# ── Strategies ──────────────────────────────────────────────────────────────

# A few names per kind, so that later layers often refer to an earlier entry.
_SERVICE_NAMES = ('svc-a', 'svc-b')
# Each check name has a fixed type: Pebble rejects a plan where a check has
# more than one of http, tcp and exec, and merging an http check into a tcp
# one would build exactly that, so the strategy never does.
_CHECK_TYPES = {'http-check': 'http', 'tcp-check': 'tcp', 'exec-check': 'exec'}
_LOG_TARGET_NAMES = ('logs-a', 'logs-b')

# Mostly a small pool, so that two layers often set the same value, which is
# where list appends and map updates can go wrong, plus any text, which has to
# survive YAML. Empty strings, lists and maps mean "not set" to both ops and
# Pebble, so values are never empty.
_words = st.sampled_from(['a', 'b', 'c', 'x y', 'on', '0']) | st.text(min_size=1)
_durations = st.sampled_from(['1s', '500ms', '2m', '1h30m'])
_ids = st.integers(min_value=0, max_value=3)  # 0 (root) is a real ID, not "unset".
_word_lists = st.lists(_words, min_size=1, max_size=3)
_word_maps = st.dictionaries(st.sampled_from(['K', 'L', 'M']), _words, min_size=1, max_size=3)
_actions = st.sampled_from(['restart', 'shutdown', 'ignore', 'success-shutdown'])


def _optional(**fields: st.SearchStrategy[Any]) -> st.SearchStrategy[dict[str, Any]]:
    return st.fixed_dictionaries({}, optional=fields)


_service_fields = _optional(**{
    'summary': _words,
    'description': _words,
    'startup': st.sampled_from(['enabled', 'disabled']),
    'command': _words,
    'after': st.lists(st.sampled_from(_SERVICE_NAMES), min_size=1, max_size=3),
    'before': st.lists(st.sampled_from(_SERVICE_NAMES), min_size=1, max_size=3),
    'requires': st.lists(st.sampled_from(_SERVICE_NAMES), min_size=1, max_size=3),
    'environment': _word_maps,
    'user': _words,
    'user-id': _ids,
    'group': _words,
    'group-id': _ids,
    'working-dir': _words,
    'on-success': _actions,
    'on-failure': _actions,
    'on-check-failure': st.dictionaries(
        st.sampled_from(list(_CHECK_TYPES)), _actions, min_size=1, max_size=2
    ),
    'backoff-delay': _durations,
    # Pebble requires a factor of at least 1.
    'backoff-factor': st.sampled_from([1.0, 1.5, 2.0, 3.0]),
    'backoff-limit': _durations,
    'kill-delay': _durations,
    # A Pebble field that ops doesn't model, which has to be merged all the same.
    'workload': _words,
})

# An empty http, tcp or exec section is the same as leaving it out, which isn't
# what these are meant to generate, so each section sets at least one field.
_check_type_fields = {
    'http': _optional(url=_words, headers=_word_maps).filter(bool),
    'tcp': _optional(port=st.integers(min_value=1, max_value=65535), host=_words).filter(bool),
    'exec': _optional(**{
        'command': _words,
        'service-context': st.sampled_from(_SERVICE_NAMES),
        'environment': _word_maps,
        'user': _words,
        'user-id': _ids,
        'group': _words,
        'group-id': _ids,
        'working-dir': _words,
    }).filter(bool),
}


def _check_fields(name: str) -> st.SearchStrategy[dict[str, Any]]:
    check_type = _CHECK_TYPES[name]

    # The section is optional, because a layer can change only a check's other
    # fields, or add the section to a check that doesn't have one yet.
    def with_type(common: dict[str, Any], sub: dict[str, Any] | None) -> dict[str, Any]:
        return {**common, check_type: sub} if sub else common

    return st.builds(
        with_type,
        _optional(
            level=st.sampled_from(['alive', 'ready']),
            startup=st.sampled_from(['enabled', 'disabled']),
            period=_durations,
            timeout=_durations,
            # ops and Pebble both treat a threshold of 0 as unset.
            threshold=st.integers(min_value=1, max_value=5),
        ),
        st.none() | _check_type_fields[check_type],
    )


_log_target_fields = _optional(
    type=st.sampled_from(['loki', 'opentelemetry', 'syslog']),
    location=_words,
    services=st.lists(st.sampled_from(('all', *_SERVICE_NAMES)), min_size=1, max_size=3),
    labels=_word_maps,
)

_overrides = st.sampled_from(['merge', 'replace'])


def _entries(
    names: Sequence[str], fields: Callable[[str], st.SearchStrategy[dict[str, Any]]]
) -> st.SearchStrategy[dict[str, dict[str, Any]]]:
    def with_override(override: str, body: dict[str, Any]) -> dict[str, Any]:
        return {'override': override, **body}

    def entries(chosen: list[str]) -> st.SearchStrategy[dict[str, dict[str, Any]]]:
        return st.fixed_dictionaries({
            name: st.builds(with_override, _overrides, fields(name)) for name in chosen
        })

    return st.lists(st.sampled_from(names), unique=True, max_size=2).flatmap(entries)


@st.composite
def _layer_dicts(draw: st.DrawFn) -> dict[str, Any]:
    layer: dict[str, Any] = {}
    services = draw(_entries(_SERVICE_NAMES, lambda _: _service_fields))
    checks = draw(_entries(list(_CHECK_TYPES), _check_fields))
    log_targets = draw(_entries(_LOG_TARGET_NAMES, lambda _: _log_target_fields))
    if services:
        layer['services'] = services
    if checks:
        layer['checks'] = checks
    if log_targets:
        layer['log-targets'] = log_targets
    return layer


_layer_stacks = st.lists(_layer_dicts(), min_size=1, max_size=4)

# ── The oracle: Pebble's CombineLayers, on plain dicts ─────────────────────

# Fields whose values are appended or updated on merge; every other field is
# replaced when the later layer sets it. ``override`` is never merged: Pebble
# keeps the override of the entry that is merged into. The names are from every
# kind of entry, which works because a name that's in more than one kind merges
# the same way in each.
_LIST_FIELDS = {'after', 'before', 'requires', 'services'}
_MAP_FIELDS = {'environment', 'on-check-failure', 'labels', 'headers'}
_NESTED_FIELDS = {'http', 'tcp', 'exec'}


def _merge(old: dict[str, Any], new: dict[str, Any]) -> None:
    for key, value in new.items():
        if key == 'override':
            continue
        if key in _LIST_FIELDS:
            old[key] = [*old.get(key, []), *value]
        elif key in _MAP_FIELDS:
            old[key] = {**old.get(key, {}), **value}
        elif key in _NESTED_FIELDS:
            sub = old.setdefault(key, {})
            _merge(sub, value)
        else:
            old[key] = value


def _combine(layers: list[dict[str, Any]]) -> dict[str, dict[str, dict[str, Any]]]:
    combined: dict[str, dict[str, dict[str, Any]]] = {
        'services': {},
        'checks': {},
        'log-targets': {},
    }
    for layer in layers:
        for kind, entries in combined.items():
            for name, entry in layer.get(kind, {}).items():
                if entry['override'] == 'merge' and name in entries:
                    _merge(entries[name], entry)
                else:
                    entries[name] = copy.deepcopy(entry)
    return combined


def _plan_sections(plan: pebble.Plan) -> dict[str, Any]:
    return {
        'services': {name: s.to_dict() for name, s in plan.services.items()},
        'checks': {name: c.to_dict() for name, c in plan.checks.items()},
        'log-targets': {name: t.to_dict() for name, t in plan.log_targets.items()},
    }


# ── Properties ──────────────────────────────────────────────────────────────

_META: dict[str, Any] = {'name': 'layers', 'containers': {'c': {}}}


def _layer(layer: dict[str, Any]) -> pebble.LayerDict:
    return cast('pebble.LayerDict', layer)


@given(_layer_dicts())
def test_layer_round_trips_through_yaml(layer: dict[str, Any]):
    parsed = pebble.Layer(_layer(layer))
    assert parsed.to_dict() == layer
    assert pebble.Layer(parsed.to_yaml()).to_dict() == layer
    assert yaml.safe_load(str(parsed)) == layer


# Merging an ID of 0 (root) over another ID is rare enough in the generated
# stacks that a small run can miss it, so always check it (see #2867).
@example([
    {
        'services': {'svc-a': {'override': 'replace', 'user-id': 1, 'group-id': 1}},
        'checks': {
            'exec-check': {'override': 'replace', 'exec': {'user-id': 1, 'group-id': 1}},
        },
    },
    {
        'services': {'svc-a': {'override': 'merge', 'user-id': 0, 'group-id': 0}},
        'checks': {
            'exec-check': {'override': 'merge', 'exec': {'user-id': 0, 'group-id': 0}},
        },
    },
])
@given(_layer_stacks)
def test_testing_container_plan_matches_pebble(layers: list[dict[str, Any]]):
    container = testing.Container(
        'c', layers={f'{i:03}': pebble.Layer(_layer(layer)) for i, layer in enumerate(layers)}
    )
    before = {label: layer.to_dict() for label, layer in container.layers.items()}

    expected = _combine(layers)
    assert _plan_sections(container.plan) == expected
    # Rendering the plan doesn't change the layers, so it's the same each time.
    assert _plan_sections(container.plan) == expected
    assert {label: layer.to_dict() for label, layer in container.layers.items()} == before


@given(_layer_stacks, st.data(), _layer_dicts(), _layer_dicts())
def test_add_layer_combine_matches_pebble(
    base: list[dict[str, Any]], data: st.DataObject, first: dict[str, Any], second: dict[str, Any]
):
    # The charm combines two layers into one label: either one of the layers
    # already in the state, or a new one after them. Pebble combines into an
    # existing layer with CombineLayers(existing, new) and keeps its place in
    # the stack.
    labels = [f'{i:03}' for i in range(len(base))]
    index = data.draw(st.integers(min_value=0, max_value=len(base)), label='index')
    target = labels[index] if index < len(base) else 'extra'

    class Charm(ops.CharmBase):
        def __init__(self, framework: ops.Framework):
            super().__init__(framework)
            framework.observe(self.on.update_status, self._on_update_status)

        def _on_update_status(self, event: ops.UpdateStatusEvent):
            container = self.unit.get_container('c')
            container.add_layer(target, _layer(first), combine=True)
            container.add_layer(target, _layer(second), combine=True)

    ctx = testing.Context(Charm, meta=_META)
    container = testing.Container(
        'c',
        can_connect=True,
        layers={
            label: pebble.Layer(_layer(layer)) for label, layer in zip(labels, base, strict=True)
        },
    )
    before = {label: layer.to_dict() for label, layer in container.layers.items()}
    state = ctx.run(ctx.on.update_status(), testing.State(containers={container}))

    if index < len(base):
        layers = [*base]
        layers[index] = _combine([base[index], first, second])
    else:
        layers = [*base, _combine([first, second])]
    assert _plan_sections(state.get_container('c').plan) == _combine(layers)
    # The input state is left alone.
    assert {label: layer.to_dict() for label, layer in container.layers.items()} == before

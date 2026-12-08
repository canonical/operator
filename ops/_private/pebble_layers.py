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

"""Internal helpers that combine Pebble layers, for the testing Pebble.

The Pebble client never combines layers, so these aren't in ops.pebble. Harness and Scenario
both use them, and Harness can't import from Scenario, so they're here rather than in either.
"""

from __future__ import annotations

import copy
import typing
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from .. import pebble


def merge_unknown_sections(target: dict[str, Any], other: Mapping[str, Any]) -> None:
    """Merge the unknown top-level sections of a layer into another.

    We don't know how to merge the entries of a section we don't model, so
    each entry replaces the entry with the same name, and any other value
    replaces the existing one.
    """
    for key, value in other.items():
        existing = target.get(key)
        if isinstance(existing, dict) and isinstance(value, dict):
            existing.update(copy.deepcopy(value))  # type: ignore
        else:
            target[key] = copy.deepcopy(value)


def merge_service(service: pebble.Service, other: pebble.Service) -> None:
    """Merge ``other`` into ``service``, modifying ``service`` in place.

    For attributes present in both objects, the attributes of ``other`` take precedence.
    """
    for name, value in other.__dict__.items():
        if name == '_unknown_fields':
            # We don't know how to merge these, so each one replaces
            # the existing value, and the others are kept.
            service._unknown_fields.update(copy.deepcopy(value))
            continue
        if name in ('user_id', 'group_id') and value is not None:
            setattr(service, name, value)
            continue
        # Pebble keeps the existing override when it merges a layer in.
        if not value or name in ('name', 'override'):
            continue
        if name in ['after', 'before', 'requires']:
            getattr(service, name).extend(value)
        elif name in ['environment', 'on_check_failure']:
            getattr(service, name).update(value)
        else:
            setattr(service, name, value)


def _merge_exec(check: pebble.Check, other: pebble.ExecDict) -> None:
    """Merges the exec settings of ``check`` with another exec definition.

    For attributes present in both objects, the attributes of ``other`` take precedence.
    """
    if check.exec is None:
        check.exec = {}
    for name, value in other.items():
        # A user or group ID of 0 (root) is an explicit value, so only None is unset.
        if name in ('user-id', 'group-id') and value is not None:
            # Pyright knows check.exec[name] should be an int because of name,
            # but not that value must be an int here because it came from items().
            check.exec[name] = value  # pyright: ignore[reportGeneralTypeIssues]
            continue
        if not value:
            continue
        if name == 'environment':
            current = check.exec.get(name, {})
            current.update(value)  # type: ignore
            check.exec[name] = current
        else:
            check.exec[name] = value


def _merge_http(check: pebble.Check, other: pebble.HttpDict) -> None:
    """Merges the http settings of ``check`` with another http definition.

    For attributes present in both objects, the attributes of ``other`` take precedence.
    """
    if check.http is None:
        check.http = {}
    for name, value in other.items():
        if not value:
            continue
        if name == 'headers':
            current = check.http.get(name, {})
            current.update(value)  # type: ignore
            check.http[name] = current
        else:
            check.http[name] = value


def _merge_tcp(check: pebble.Check, other: pebble.TcpDict) -> None:
    """Merges the tcp settings of ``check`` with another tcp definition.

    For attributes present in both objects, the attributes of ``other`` take precedence.
    """
    if check.tcp is None:
        check.tcp = {}
    for name, value in other.items():
        if not value:
            continue
        check.tcp[name] = value


def merge_check(check: pebble.Check, other: pebble.Check) -> None:
    """Merges ``check`` with another check definition.

    For attributes present in both objects, the attributes of ``other`` take precedence.
    """
    for name, value in other.__dict__.items():
        if name == '_unknown_fields':
            # We don't know how to merge these, so each one replaces
            # the existing value, and the others are kept.
            check._unknown_fields.update(copy.deepcopy(value))
            continue
        # 'not value' is safe here because a threshold of 0 is valid but
        # inconsistently applied and not of any actual use, and the other
        # fields are strings where the empty string means 'not in the layer'.
        # Pebble keeps the existing override when it merges a layer in.
        if not value or name in ('name', 'override'):
            continue
        if name == 'http':
            _merge_http(check, value)
        elif name == 'tcp':
            _merge_tcp(check, value)
        elif name == 'exec':
            _merge_exec(check, value)
        elif name == 'startup' and value == pebble.CheckStartup.UNSET:
            continue
        elif name == 'level' and value == pebble.CheckLevel.UNSET:
            # Like every other field, a level the other layer does not
            # set leaves this layer's level alone (which is what Pebble
            # does when it combines the layers). This is a separate case
            # from startup because CheckLevel.UNSET means 'there is no
            # level', while CheckStartup.UNSET means 'use the default'.
            continue
        else:
            setattr(check, name, value)


def merge_log_target(target: pebble.LogTarget, other: pebble.LogTarget) -> None:
    """Merges ``target`` with another log target definition.

    For attributes present in both objects, the attributes of ``other`` take precedence.
    """
    for name, value in other.__dict__.items():
        if name == '_unknown_fields':
            # We don't know how to merge these, so each one replaces
            # the existing value, and the others are kept.
            target._unknown_fields.update(copy.deepcopy(value))
            continue
        # Pebble keeps the existing override when it merges a layer in.
        if not value or name in ('name', 'override'):
            continue
        if name == 'labels':
            getattr(target, name).update(value)
        elif name == 'services':
            getattr(target, name).extend(value)
        else:
            setattr(target, name, value)


_LayerItemT = typing.TypeVar('_LayerItemT', pebble.Service, pebble.Check, pebble.LogTarget)


def combine_layers(
    layers: Iterable[tuple[str, pebble.Layer]], *, check_override: bool = False
) -> pebble.Layer:
    """Combine layers into a single layer, the way Pebble's ``CombineLayers`` does.

    Later layers override earlier ones. The layers passed in are not changed.

    Args:
        layers: The label and layer of each layer, in the order to combine them.
        check_override: Whether a missing or invalid ``override`` is an error, as it
            is in Pebble. If it isn't checked, anything other than ``merge`` replaces.

    Raises:
        ValueError: If ``check_override`` is true and a service, check, or log target
            has a missing or invalid ``override``.
    """
    combined = pebble.Layer()

    def combine(
        label: str,
        kind: str,
        old: dict[str, _LayerItemT],
        new: dict[str, _LayerItemT],
        merge: Callable[[_LayerItemT, _LayerItemT], None],
    ) -> None:
        for name, item in new.items():
            if check_override and not item.override:
                raise ValueError(f'layer "{label}" must define "override" for {kind} "{name}"')
            if check_override and item.override not in ('merge', 'replace'):
                raise ValueError(
                    f'layer "{label}" has invalid "override" value for {kind} "{name}"'
                )
            if item.override == 'merge' and name in old:
                merge(old[name], item)
            else:
                old[name] = copy.deepcopy(item)

    for label, layer in layers:
        combined.summary = layer.summary
        combined.description = layer.description
        combine(label, 'service', combined.services, layer.services, merge_service)
        combine(label, 'check', combined.checks, layer.checks, merge_check)
        combine(label, 'log target', combined.log_targets, layer.log_targets, merge_log_target)
        merge_unknown_sections(combined._unknown_fields, layer._unknown_fields)

    # Pebble then fills in defaults, including a check threshold of 3, which appears in the plan:
    # https://github.com/canonical/pebble/blob/4765ef090d78ec23da69cff63a0bbf44ba207c22/internals/plan/plan.go#L806-L839
    # This deliberately doesn't. Charm tests compare the plan with the layers they added, so a
    # threshold they didn't set would break them. The default is filled in where the threshold is
    # reported instead: in Harness's CheckInfo, and in Scenario's consistency checker.
    return combined

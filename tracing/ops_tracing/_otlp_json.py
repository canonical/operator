# Copyright 2025 Canonical Ltd.
#
# Licensed under the Apache License, Version 2.0 (the "License"); you may not use this
# file except in compliance with the License. You may obtain a copy of the License at
#
# http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software distributed under
# the License is distributed on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF
# ANY KIND, either express or implied. See the License for the specific language
# governing permissions and limitations under the License.

"""OTLP/JSON encoder for OpenTelemetry spans.

Originally vendored from https://github.com/dimaqq/otlp-json.
"""

from __future__ import annotations

import base64
import contextlib
import json
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from opentelemetry._logs import LogRecord
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import Event, ReadableSpan
    from opentelemetry.sdk.util.instrumentation import InstrumentationScope
    from opentelemetry.trace import Link
    from opentelemetry.trace.status import Status


__all__ = [
    'CONTENT_TYPE',
    'encode_spans',
]

CONTENT_TYPE = 'application/json'


def encode_spans(spans: Sequence[ReadableSpan]) -> bytes:
    """Encode a sequence of spans into an OTLP/JSON payload."""
    resource_cache: dict[Resource, tuple] = {}
    scope_cache: dict[InstrumentationScope, tuple] = {}

    def linearise(span: ReadableSpan) -> tuple[tuple, tuple]:
        r = span.resource
        if r not in resource_cache:
            resource_cache[r] = (r.schema_url, tuple(r.attributes.items()))
        s = span.instrumentation_scope
        assert s  # ruff: ignore[assert]  # OpenTelemetry SDK invariant: spans have a scope.
        assert s.attributes is not None  # ruff: ignore[assert]  # SDK invariant.
        if s not in scope_cache:
            scope_cache[s] = (
                s.schema_url,
                s.name,
                s.version,
                tuple(s.attributes.items()),
            )
        return (resource_cache[r], scope_cache[s])

    spans = sorted(spans, key=linearise)
    rv = {'resourceSpans': []}
    last_resource = last_scope = None
    for span in spans:
        assert span.resource  # ruff: ignore[assert]  # SDK invariant: spans have a resource.
        assert span.instrumentation_scope  # ruff: ignore[assert]  # SDK invariant.
        if span.resource != last_resource:
            last_resource = span.resource
            last_scope = None
            rv['resourceSpans'].append({
                'resource': _resource(span.resource),
                'scopeSpans': [],
            })
        if span.instrumentation_scope != last_scope:
            last_scope = span.instrumentation_scope
            rv['resourceSpans'][-1]['scopeSpans'].append({
                'scope': _scope(span.instrumentation_scope),
                'spans': [],
            })
        rv['resourceSpans'][-1]['scopeSpans'][-1]['spans'].append(_span(span))
    return json.dumps(rv, separators=(',', ':')).encode('utf-8')


def _resource(resource: Resource) -> dict[str, Any]:
    # TODO: add schema_url once that lands in opentelemetry-sdk
    return _attributes(resource)


def _attributes(
    thing: Resource | InstrumentationScope | ReadableSpan | Event | Link | LogRecord,
) -> dict[str, Any]:
    rv = {'attributes': [], 'droppedAttributesCount': 0}

    assert thing.attributes is not None  # ruff: ignore[assert]  # SDK invariant.
    for k, v in thing.attributes.items():
        with contextlib.suppress(ValueError):
            rv['attributes'].append({'key': k, 'value': _value(v)})

    # Count both the attributes the SDK dropped (for example, due to span limits)
    # and the ones that couldn't be encoded. A Resource doesn't track dropped attributes.
    sdk_dropped = getattr(thing, 'dropped_attributes', 0)
    encoder_dropped = len(thing.attributes) - len(rv['attributes'])
    rv['droppedAttributesCount'] = sdk_dropped + encoder_dropped  # type: ignore

    for k in ('attributes', 'droppedAttributesCount'):
        if not rv[k]:
            del rv[k]

    return rv


def _ensure_homogeneous(value: Sequence[Any]) -> Sequence[Any]:
    # TODO: empty lists are allowed, aren't they?
    if len(types := {type(v) for v in value}) > 1:
        raise ValueError(f'Attribute value arrays must be homogeneous, got {types=}')
    return value


def _value(v: Any) -> dict[str, Any]:
    if isinstance(v, bool):
        return {'boolValue': bool(v)}
    if isinstance(v, int):
        return {'intValue': str(int(v))}
    if isinstance(v, float):
        return {'doubleValue': float(v)}
    if isinstance(v, bytes):
        # OTLP/JSON encodes bytes as base64; only trace and span IDs use hex.
        return {'bytesValue': base64.b64encode(v).decode('ascii')}
    if isinstance(v, str):
        return {'stringValue': str(v)}
    if isinstance(v, Sequence):
        return {'arrayValue': {'values': [_value(e) for e in _ensure_homogeneous(v)]}}
    if isinstance(v, Mapping):
        return {
            'kvlistValue': {'values': [{'key': k, 'value': _value(vv)} for k, vv in v.items()]}
        }

    raise ValueError(f'Cannot convert attribute value of {type(v)=}')


def _scope(scope: InstrumentationScope) -> dict[str, str]:
    rv = {
        'name': scope.name,
        # Upstream code for attrs and schema has landed, but wasn't released yet
        # https://github.com/open-telemetry/opentelemetry-python/pull/4359
        # "schema_url": scope.schema_url,  # check if it may be null
        # **_attributes(scope),
    }
    if scope.version:
        rv['version'] = scope.version
    return rv


_REMOTE = 0x300
_LOCAL = 0x100


def _span(span: ReadableSpan) -> dict[str, Any]:
    assert span.context  # ruff: ignore[assert]  # SDK invariant: ReadableSpan has a context.
    rv = {
        'name': span.name,
        # The Python SpanKind enum uses INTERNAL=0, SERVER=1, CLIENT=2, and so on.
        # OTLP reserves 0 for SPAN_KIND_UNSPECIFIED, and has INTERNAL=1, SERVER=2 ...
        'kind': span.kind.value + 1,
        'traceId': _trace_id(span.context.trace_id),
        'spanId': _span_id(span.context.span_id),
        'flags': _REMOTE if span.parent and span.parent.is_remote else _LOCAL,
        'startTimeUnixNano': str(span.start_time),
        'endTimeUnixNano': str(span.end_time),  # can this be unset?
        'status': _status(span.status),
        **_attributes(span),
    }

    if span.parent:
        rv['parentSpanId'] = _span_id(span.parent.span_id)

    # TODO: is this field really nullable?
    if span.events:
        rv['events'] = [_event(e) for e in span.events]

    return rv


def _trace_id(trace_id: int) -> str:
    if not 0 <= trace_id < 2**128:
        raise ValueError(f'The {trace_id=} is out of bounds')
    return hex(trace_id)[2:].rjust(32, '0')


def _span_id(span_id: int) -> str:
    if not 0 <= span_id < 2**64:
        raise ValueError(f'The {span_id=} is out of bounds')
    return hex(span_id)[2:].rjust(16, '0')


def _status(status: Status) -> dict[str, Any]:
    rv = {}
    if status.status_code.value:
        rv['code'] = status.status_code.value
    if status.description:
        rv['message'] = status.description
    return rv


def _event(event: Event) -> dict[str, Any]:
    rv = {
        'name': event.name,
        'timeUnixNano': str(event.timestamp),
        **_attributes(event),
    }
    # TODO: any optional attributes?
    return rv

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

"""Coercion of decoded relation data into dataclass fields."""

from __future__ import annotations

import builtins
import collections.abc
import dataclasses
import enum
import logging
import sys
import types
import typing
from collections.abc import Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, Literal, TypeGuard, TypeVar, cast, get_type_hints

if TYPE_CHECKING:
    from _typeshed import DataclassInstance
    from typing_extensions import TypeAliasType, TypeIs

_D = TypeVar('_D', bound='DataclassInstance')

logger = logging.getLogger(__name__)


# Builtin collections other than the mappings, which are built separately.
_BUILTIN_COLLECTION_TYPES = (list, tuple, set, frozenset)
# frozendict is new in Python 3.15.
_FROZENDICT: type | None = getattr(builtins, 'frozendict', None)
_BUILTIN_MAPPING_TYPES: tuple[type, ...] = (dict,) if _FROZENDICT is None else (dict, _FROZENDICT)

# Abstract collection annotations don't name a type to build, so each is
# built as a concrete type that satisfies it. The read-only sequence types
# would be better built as a tuple, but charms may rely on getting a list, so
# that change is left for the next major release (#2350).
_ABSTRACT_COLLECTION_TYPES: dict[object, type] = {
    collections.abc.Iterable: list,
    collections.abc.Collection: list,
    collections.abc.Sequence: list,
    collections.abc.MutableSequence: list,
    collections.abc.Set: frozenset,
    collections.abc.MutableSet: set,
    collections.abc.Mapping: dict,
    collections.abc.MutableMapping: dict,
}
# A mapping is an Iterable or Collection of its keys, so a mapping value
# satisfies these annotations and they are built from its keys.
_MAPPING_KEY_TYPES = (collections.abc.Iterable, collections.abc.Collection)


def is_pydantic_class(tp: object) -> bool:
    """Report whether ``tp`` is a Pydantic model or Pydantic dataclass, without importing Pydantic.

    Every Pydantic 2 model and dataclass has its own ``__pydantic_validator__``.
    ``pydantic.dataclasses.is_pydantic_dataclass`` checked for it before
    Pydantic 2.11, and ``__is_pydantic_dataclass__`` only exists from 2.11.
    """
    # The validator must be the class's own: a plain dataclass that subclasses
    # a Pydantic class inherits its parent's, and validating with that builds
    # the parent and drops the subclass's fields.
    return isinstance(tp, type) and '__pydantic_validator__' in tp.__dict__


def _is_pydantic_model(tp: object) -> bool:
    """Report whether class ``tp`` is a Pydantic ``BaseModel``, without importing Pydantic."""
    # A Pydantic dataclass also has a validator, but no model_validate.
    # model_validate is only defined on BaseModel, so a model always inherits it.
    return is_pydantic_class(tp) and hasattr(tp, 'model_validate')


def _type_alias_types() -> tuple[type[TypeAliasType], ...]:
    """Return the ``TypeAliasType`` classes that a charm may be using."""
    # Before Python 3.12, typing_extensions.TypeAliasType is the only one, and
    # it can only be in use if the charm has imported it.
    typing_extensions = sys.modules.get('typing_extensions')
    candidates = (
        getattr(typing, 'TypeAliasType', None),
        getattr(typing_extensions, 'TypeAliasType', None),
    )
    return tuple(c for c in candidates if c is not None)


def _resolve_alias(tp: object) -> object:
    """Resolve a ``type`` statement alias, such as ``type Pets = list[Pet]``, to its value.

    An alias that can't be evaluated, for example because it refers to a name
    that isn't defined, is returned unchanged, so its value is passed through.
    ``Annotated[X, ...]`` is also resolved to ``X``, at any depth of aliases.
    """
    alias_types = _type_alias_types()
    seen: set[int] = set()
    while True:
        if typing.get_origin(tp) is typing.Annotated:
            # Annotated metadata doesn't change the type. get_type_hints
            # strips it from a field's hint, but not from a type alias's
            # value, which is only evaluated here.
            tp = typing.get_args(tp)[0]
            continue
        origin = typing.get_origin(tp)
        alias = tp if isinstance(tp, alias_types) else origin
        if not isinstance(alias, alias_types) or id(alias) in seen:
            return tp
        seen.add(id(alias))
        try:
            value = alias.__value__
        except (NameError, TypeError):
            return tp
        # A generic alias only needs its arguments substituted if its
        # value uses the alias's type parameters.
        if alias is origin and getattr(value, '__parameters__', ()):
            try:
                value = value[typing.get_args(tp)]
            except TypeError:
                return tp
        tp = value


_Shape = Literal['mapping', 'sequence', 'scalar']
_ANY_SHAPE: frozenset[_Shape] = frozenset(typing.get_args(_Shape))


def _is_mapping(value: object) -> TypeIs[Mapping[object, object]]:
    """Report whether a decoded ``value`` is a mapping."""
    return isinstance(value, Mapping)


def _is_iterable(value: object) -> TypeGuard[Iterable[object]]:
    """Report whether a decoded ``value`` is iterable, other than a str or bytes."""
    # A str or bytes is iterable, but isn't a collection of anything the
    # charm meant.
    return isinstance(value, Iterable) and not isinstance(value, (str, bytes))


def _is_dataclass_class(tp: object) -> bool:
    """Report whether ``tp`` is a dataclass, rather than an instance of one."""
    return isinstance(tp, type) and dataclasses.is_dataclass(tp)


def _value_shape(value: object) -> _Shape:
    """Report whether a decoded ``value`` is a mapping, a sequence, or a scalar."""
    if _is_mapping(value):
        return 'mapping'
    if _is_iterable(value):
        return 'sequence'
    return 'scalar'


def _accepted_shapes(tp: object) -> frozenset[_Shape]:
    """Report which value shapes the annotation ``tp`` can be coerced from.

    Only the annotation is inspected; nothing is constructed, so the check has
    no side effects.
    """
    tp = _resolve_alias(tp)
    # A type alias that can't be resolved accepts a value of any shape, which is
    # then passed through.
    alias_types = _type_alias_types()
    if (
        tp is Any
        or tp is object
        or isinstance(tp, alias_types)
        or isinstance(typing.get_origin(tp), alias_types)
    ):
        return _ANY_SHAPE
    kind = typing.get_origin(tp) or tp
    if kind in _MAPPING_KEY_TYPES:
        return frozenset({'sequence', 'mapping'})
    kind = _ABSTRACT_COLLECTION_TYPES.get(kind, kind)
    if isinstance(kind, type) and issubclass(kind, _BUILTIN_COLLECTION_TYPES):
        return frozenset({'sequence'})
    if (
        (isinstance(kind, type) and issubclass(kind, Mapping))
        or _is_dataclass_class(tp)
        or _is_dataclass_class(typing.get_origin(tp))
        or _is_pydantic_model(tp)
    ):
        return frozenset({'mapping'})
    return frozenset({'scalar'})


def _shape_fits(tp: object, value: object) -> bool:
    """Report whether a decoded ``value`` has a shape that annotation ``tp`` accepts."""
    return _value_shape(value) in _accepted_shapes(tp)


def _shape_error(tp: object, value: object) -> TypeError:
    """Describe a decoded ``value`` that has a shape that ``tp`` doesn't accept.

    A str, bytes or mapping is iterable, so coercing it element-wise would
    silently give a list of characters or keys, and a non-mapping for a
    dataclass would give an object built entirely from defaults: refuse
    rather than hand back the wrong answer.
    """
    expected = ' or '.join(sorted(_accepted_shapes(tp)))
    name = tp.__name__ if isinstance(tp, type) else tp
    return TypeError(f'expected a {expected} for {name}, got {type(value).__name__}')


def _coerce_field(tp: object, value: object) -> object:
    """Coerce a decoded ``value`` into the dataclass field type ``tp``.

    The rules are documented on :meth:`ops.Relation.load`. Raises
    ``TypeError`` if the value has a shape that ``tp`` doesn't accept, or
    matches none of a ``Union`` field's members.
    """
    tp = _resolve_alias(tp)
    origin = typing.get_origin(tp)
    args = typing.get_args(tp)
    if origin is None:
        # A bare collection annotation, such as `set` or `Sequence`, still names
        # the collection to build, although not the type of its items.
        if tp in _ABSTRACT_COLLECTION_TYPES or (
            isinstance(tp, type) and tp in (*_BUILTIN_COLLECTION_TYPES, *_BUILTIN_MAPPING_TYPES)
        ):
            origin = tp
        elif isinstance(tp, type):
            return _coerce_class(tp, value)
        else:
            # Any, TypeVars, NewTypes and the like aren't classes, so there is
            # nothing to build.
            return value
    if origin is typing.Union or origin is types.UnionType:
        return _coerce_union(tp, args, value)
    if _is_dataclass_class(origin) and not is_pydantic_class(origin):
        # A parametrised generic dataclass, such as Box[int], is built as Box,
        # with its fields' type parameters replaced by the type arguments.
        # A TypeVarTuple parameter can take any number of arguments, so there's
        # no one-to-one mapping to substitute, and the fields are left as is.
        params: tuple[object, ...] = getattr(origin, '__parameters__', ())
        type_args: dict[object, object] = {}
        if len(params) == len(args):
            type_args = dict(zip(params, args, strict=True))
        return _coerce_class(cast('type[object]', origin), value, type_args)
    concrete = _ABSTRACT_COLLECTION_TYPES.get(origin, origin)
    if not args:
        if concrete is tuple:
            args = (Any, ...)
        elif concrete in _BUILTIN_MAPPING_TYPES:
            args = (Any, Any)
        else:
            args = (Any,)
    if concrete in _BUILTIN_COLLECTION_TYPES:
        return _coerce_sequence(tp, concrete, args, value)
    if concrete in _BUILTIN_MAPPING_TYPES and len(args) == 2:
        return _coerce_mapping(tp, concrete, args[0], args[1], value)
    # Literal and other constructed generics: accept the value as-is.
    return value


def _coerce_class(
    tp: type[object], value: object, type_args: Mapping[object, object] | None = None
) -> object:
    """Coerce ``value`` against a class ``tp``.

    Builds a dataclass, enum, or Pydantic model; any other class is passed
    through as-is. ``type_args`` maps a generic dataclass's type parameters to
    the type arguments it was given, if any.
    """
    if issubclass(tp, enum.Enum):
        try:
            return tp(value)
        except ValueError:
            # The stdlib message includes the value, which may be sensitive.
            raise ValueError(f'invalid value for {tp.__name__}') from None
    if is_pydantic_class(tp):
        # A Pydantic model or Pydantic dataclass does its own coercion and
        # validation, including aliases.
        # Pydantic isn't imported, so its validator is untyped here.
        return cast('Any', tp).__pydantic_validator__.validate_python(value)
    if dataclasses.is_dataclass(tp):
        if isinstance(value, tp):
            # Already the class we want, for example built by a custom
            # decoder, so there is nothing to coerce.
            return value
        # Without this, a remote app writing a string or a list where a nested
        # dataclass belongs gets a default-constructed object that corresponds
        # to nothing in the relation data: `field.name not in 'oops'` is False for
        # every field, so every one is skipped.
        if not _is_mapping(value):
            raise _shape_error(tp, value)
        return build_dataclass(tp, value, type_args=type_args)
    return value


def _coerce_union(tp: object, args: tuple[object, ...], value: object) -> object:
    """Coerce ``value`` against the member of union ``tp`` that its shape matches."""
    # Nested unions are flattened when defined, but not through a type alias,
    # so expand those here.
    members: list[object] = []
    accepts_none = False
    pending = list(args)
    seen: set[int] = set()
    while pending:
        member = _resolve_alias(pending.pop(0))
        if id(member) in seen:
            continue
        seen.add(id(member))
        if typing.get_origin(member) in (typing.Union, types.UnionType):
            pending[:0] = typing.get_args(member)
        elif member is type(None):
            accepts_none = True
        else:
            members.append(member)
    # A null is for the None member, so there is nothing to coerce. Without
    # one, a null is matched like any other scalar.
    if value is None and accepts_none:
        return None
    # A value that a custom decoder has already built as one of the members has
    # nothing left to coerce, as for a dataclass field in _coerce_class.
    if any(_is_already_built(member, value) for member in members):
        return value
    # Pick the member by the shape of the decoded value alone, checking
    # every member so that the result doesn't depend on the order they are
    # declared in. Where more than one member fits (an enum and a str both
    # take a string, for example), there's no principled way to choose, so
    # accept the value as-is.
    if len(members) > 1:
        fits = [m for m in members if _shape_fits(m, value)]
        if not fits:
            raise TypeError(f'expected a value matching one of {tp}, got {type(value).__name__}')
        members = fits
    if len(members) == 1:
        return _coerce_field(members[0], value)
    return value


def _is_already_built(member: object, value: object) -> bool:
    """Report whether ``value`` is already an instance of union ``member``."""
    if isinstance(member, type):
        # A mapping is a Collection, but a Collection field is built as a list
        # of its keys, so an abstract collection still needs building.
        if member in _ABSTRACT_COLLECTION_TYPES:
            return False
        cls: type = member
    else:
        # A parametrised collection, such as list[int], may still need its
        # items coerced, but a parametrised generic dataclass is built as its
        # class.
        origin = typing.get_origin(member)
        if not (isinstance(origin, type) and dataclasses.is_dataclass(origin)):
            return False
        cls = origin
    try:
        return isinstance(value, cls)
    except TypeError:
        # Any, and a Protocol that isn't runtime_checkable, can't be used with
        # isinstance.
        return False


def _is_unpacked(arg: object) -> bool:
    """Report whether type argument ``arg`` is unpacked, such as ``*tuple[str, ...]``."""
    if getattr(arg, '__unpacked__', False):
        return True
    origin = typing.get_origin(arg)
    if origin is None:
        return False
    # Before Python 3.12, typing_extensions.Unpack is a separate object from
    # typing.Unpack, and it can only be in use if the charm has imported it.
    typing_extensions = sys.modules.get('typing_extensions')
    return origin is getattr(typing, 'Unpack', None) or origin is getattr(
        typing_extensions, 'Unpack', None
    )


def _coerce_sequence(tp: object, origin: type, args: tuple[object, ...], value: object) -> object:
    """Coerce the elements of ``value`` against sequence type ``tp``."""
    # A mapping passes the check only for an Iterable or Collection field, and
    # iterating it gives its keys.
    if not (_is_iterable(value) and _shape_fits(tp, value)):
        raise _shape_error(tp, value)
    if origin is tuple:
        if len(args) == 2 and args[1] is Ellipsis:
            return tuple(_coerce_field(args[0], v) for v in value)
        # An unpacked member such as *tuple[str, ...] makes the number of
        # positions variable, which isn't supported, and an Ellipsis anywhere
        # other than tuple[X, ...] isn't a valid annotation, so build a tuple
        # without coercing its elements.
        if Ellipsis in args or any(_is_unpacked(a) for a in args):
            return tuple(value)
        items = tuple(value)
        if len(items) != len(args):
            raise ValueError(f'expected {len(args)} items for {tp}, got {len(items)}')
        return tuple(_coerce_field(t, v) for t, v in zip(args, items, strict=True))
    if origin is set:
        return {_coerce_field(args[0], v) for v in value}
    if origin is frozenset:
        return frozenset(_coerce_field(args[0], v) for v in value)
    return [_coerce_field(args[0], v) for v in value]


def _coerce_mapping(
    tp: object, origin: type, key_type: object, value_type: object, value: object
) -> object:
    """Coerce the keys and values of ``value`` against the key and value types of ``tp``."""
    if not _is_mapping(value):
        raise _shape_error(tp, value)
    coerced = {_coerce_field(key_type, k): _coerce_field(value_type, v) for k, v in value.items()}
    return coerced if origin is dict else origin(coerced)


def _substitute_type_args(tp: object, type_args: Mapping[object, object]) -> object:
    """Replace the type parameters in annotation ``tp`` with their arguments in ``type_args``.

    An annotation that can't be substituted is returned unchanged, so its
    value is passed through.
    """
    if isinstance(tp, TypeVar):
        return type_args.get(tp, tp)
    params = getattr(tp, '__parameters__', ())
    if not params:
        return tp
    try:
        return cast('Any', tp)[tuple(type_args.get(p, p) for p in params)]
    except TypeError:
        return tp


def build_dataclass(
    cls: type[_D],
    # A Mapping's key type is invariant, so Relation.load's str-keyed data and
    # a decoded mapping, whose keys can be of any type, need separate arms.
    data: Mapping[object, object] | Mapping[str, object],
    args: Sequence[object] = (),
    extra_kwargs: Mapping[str, object] | None = None,
    *,
    type_args: Mapping[object, object] | None = None,
) -> _D:
    """Construct dataclass ``cls`` from ``data``, ``args``, and ``extra_kwargs``.

    Recursively coerces the values in ``data`` to match each field's type
    hint. A key in ``data`` that doesn't name a field, including one that
    isn't a ``str``, is ignored. The caller's ``args`` and ``extra_kwargs``
    are passed through as given rather than coerced; a name in both
    ``extra_kwargs`` and ``data`` is taken from ``data``. ``type_args`` maps
    the type parameters of a generic ``cls`` to the type arguments that
    replace them in the type hints.

    Falls back to passing the values in ``data`` that name a field without
    coercing them if ``get_type_hints`` raises, which happens even if a single
    field's annotation is unresolvable, because ``get_type_hints`` resolves
    every field at once. This is most likely to happen with a
    ``TYPE_CHECKING``-only import that has no runtime name.

    Raises ``TypeError`` (via the dataclass ``__init__``) if a required field is
    missing or an item in ``args`` fills a field that is also in ``data``, and
    ``ValueError``/``TypeError`` from coercion of malformed values.
    """
    extra_kwargs = extra_kwargs or {}
    hints: dict[str, Any]
    try:
        hints = get_type_hints(cls)
    except (NameError, TypeError) as e:
        msg = 'Unable to resolve type hints for %s, not coercing relation data: %s'
        logger.debug(msg, cls.__name__, e)
        hints = {}
    kwargs: dict[str, object] = {}
    for field in dataclasses.fields(cls):
        if field.name not in data:
            continue
        value = data[field.name]
        # A field always has a hint unless __annotations__ was changed after
        # the class was made; treat a missing one as unresolvable.
        hint = hints.get(field.name)
        if hint is not None:
            if type_args:
                hint = _substitute_type_args(hint, type_args)
            value = _coerce_field(hint, value)
        kwargs[field.name] = value
    # Relation data wins over a keyword argument of the same name.
    return cls(*args, **{**extra_kwargs, **kwargs})

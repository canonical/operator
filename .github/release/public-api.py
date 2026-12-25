# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Print what each public module of ops exports, for the changelog and notes.

Called by the propose-release workflow, from its own checkout of the default
branch. The calling environment needs the branch being released to be
installed with its `testing` extra. The model drafting the notes uses the
output to check where a charm imports a name from, instead of guessing from
the module a commit message names. The changelog tool puts the names in
backticks.
"""

from __future__ import annotations

import types

import ops
import ops.hookcmds
import ops.pebble
import ops.testing


def exported(module: types.ModuleType) -> list[str]:
    """The module's `__all__`, or its own public names if it has none."""
    names = getattr(module, '__all__', None)
    if names is not None:
        return sorted(set(names))
    # ops.pebble has no __all__, so take the names it defines itself, rather
    # than the ones it imports.
    return sorted(
        name
        for name in dir(module)
        if not name.startswith('_')
        and getattr(getattr(module, name), '__module__', None) == module.__name__
    )


def main() -> None:
    """Print one line per module: its name, then what it exports."""
    for module in (ops, ops.pebble, ops.testing, ops.hookcmds):
        print(f'{module.__name__}: {", ".join(exported(module))}')


if __name__ == '__main__':
    main()

# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Install a charm's Python dependencies the way its build plugin would.

This follows what ``charmcraft pack`` does, so that a charm can be run in a
virtual environment with its own dependencies rather than the test's. Rather
than reading requirements files itself, it gives pip and uv the same
arguments that charmcraft does, from the same directory: the part's
``source`` and ``source-subdir``. Two plugins are supported:

* ``python``: ``pip install --no-deps`` with the part's
  ``python-constraints``, ``python-requirements`` and ``python-packages``. As
  with charmcraft's python plugin, the ``PYDEPS`` of the charm's libraries
  aren't included.
* ``uv``: what ``uv sync`` would install from the charm's ``uv.lock``, with
  the same options as charmcraft's uv plugin and the part's ``uv-extras``
  and ``uv-groups``. Unlike charmcraft, which uses the lockfile as it is, a
  ``uv.lock`` that's out of date with ``pyproject.toml`` is an error, so that
  the charm isn't tested with dependencies other than the ones it asks for.

The charm's own ``ops``, ``ops-scenario`` and ``ops-tracing`` are never left
installed: the charm uses the test's. Whatever runs the charm in this
environment has to make the test's own ``ops`` importable. This module only
makes sure the charm's copies can't shadow it.

Charms that use an extension, such as ``flask-framework``, aren't supported:
the extension adds parts that aren't in ``charmcraft.yaml``, and this module
doesn't expand extensions. Charms with more than one part that installs
Python dependencies aren't supported either.

A part's override scripts, such as ``override-build``, aren't run, so
anything they install is missing from the environment.
"""

from __future__ import annotations

import dataclasses
import pathlib
import re
import shlex
import shutil
import subprocess
import sys
from collections.abc import Iterator, Mapping, Sequence
from typing import cast

import yaml

# The build plugins that dependencies can be found for.
_SUPPORTED_PLUGINS = ('python', 'uv')
# Plugins that are charmcraft's, but that dependencies can't be found for.
_UNSUPPORTED_PLUGINS = ('poetry', 'reactive')
# craft-parts' built-in plugins that don't install Python dependencies, so are
# skipped. Any other plugin, including the ones charmcraft unregisters (colcon
# and ruby), might install some, so the charm is refused.
_OTHER_PLUGINS = (
    'ant', 'autotools', 'bazel', 'cargo-use', 'cmake', 'dotnet', 'dump', 'go', 'go-use',
    'gradle', 'gradle-use', 'jlink', 'make', 'maven', 'maven-use', 'meson', 'nil', 'npm',
    'npm-use', 'qmake', 'rust', 'scons',
)  # fmt: skip

# The charm's environment never has these installed: the test's own are used.
# ops-scenario and ops-tracing pin an exact ops version, so they have to match
# the test's ops too.
_OPS_DISTRIBUTIONS = ('ops', 'ops-scenario', 'ops-tracing')

# Both ways a charm can end up with the charm plugin give the same advice.
_CHARM_PLUGIN_ADVICE = 'deprecated charm plugin. Move the charm to the uv or python plugin.'


class _RequirementsError(Exception):
    """The charm's dependencies can't be found or installed."""


@dataclasses.dataclass(frozen=True)
class _Requirements:
    """What to install for a charm, as arguments for ``pip install --no-deps``."""

    directory: pathlib.Path
    """The part's build directory. Relative paths in ``args`` are relative to it."""

    args: tuple[str, ...]
    """Requirements and options, as separate command-line arguments."""

    check: bool = False
    """Whether to run ``pip check`` after installing, as charmcraft's python plugin does.

    It isn't run for the uv plugin: our ``uv export`` leaves out ``ops``,
    and a locked package that depends on it would fail the check.
    """


def install_charm_requirements(charm_root: pathlib.Path, python: pathlib.Path) -> None:
    """Install the charm's dependencies into the environment that ``python`` runs in.

    The list of dependencies is complete, as it is for charmcraft, so they
    are installed without resolving dependencies. The charm's own ``ops``,
    ``ops-scenario`` and ``ops-tracing`` are then removed. (Our ``uv export``
    never includes them, but a python-plugin charm's requirements file
    usually lists ``ops``, and can list the others.)

    Raises:
        _RequirementsError: if the charm's dependencies can't be found (see
            :func:`charm_requirements`), installing them fails, or ``python``
            can't be run, or is the interpreter running the tests, whose
            ``ops`` would be removed.
    """
    if _prefix(python) == pathlib.Path(sys.prefix).resolve():
        raise _RequirementsError(
            "Refusing to install a charm's dependencies into the test's own environment."
        )
    requirements = charm_requirements(charm_root)
    if requirements.args:
        install = _pip(python, 'install', '--no-deps', *requirements.args)
        _run(install, cwd=requirements.directory)
    # Before ops is removed, which deliberately leaves dependencies missing.
    if requirements.check:
        _run(_pip(python, 'check'))
    _run(_pip(python, 'uninstall', *_OPS_DISTRIBUTIONS))


def _prefix(python: pathlib.Path) -> pathlib.Path:
    """The environment that ``python`` runs in.

    This runs ``python`` to get its ``sys.prefix``. The interpreter's path
    isn't enough: a virtual environment's interpreter is usually a symlink
    to the base one, so resolving the path finds the base installation.
    """
    cmd = [str(python), '-c', 'import sys; print(sys.prefix)']
    try:
        result = subprocess.run(cmd, capture_output=True, text=True)
    except OSError as e:
        raise _RequirementsError(f"Can't run {python}: {e.strerror}.") from e
    if result.returncode != 0:
        raise _RequirementsError(f'`{shlex.join(cmd)}` failed:\n{result.stderr.strip()}\n')
    return pathlib.Path(result.stdout.strip()).resolve()


def _pip(python: pathlib.Path, command: str, *args: str) -> list[str]:
    """A pip command for the environment that ``python`` runs in.

    uv is used if it's on PATH, because an environment that uv made has no
    pip. Otherwise, the test's own pip is used, as charmcraft does.
    """
    # pip check's report is its normal output, so --quiet would hide why it failed.
    quiet = [] if command == 'check' else ['--quiet']
    if uv := shutil.which('uv'):
        # uv pip only accepts --python after the command, and warns on --yes for uninstall.
        return [uv, 'pip', command, *quiet, '--python', str(python), *args]
    # pip only accepts --python before the command, and requires --yes for uninstall.
    yes = ['--yes'] if command == 'uninstall' else []
    return [sys.executable, '-m', 'pip', '--python', str(python), command, *quiet, *yes, *args]


def _run(cmd: Sequence[str], cwd: pathlib.Path | None = None) -> None:
    """Run ``cmd``, raising its command line and output as an error if it fails."""
    result = subprocess.run(cmd, capture_output=True, text=True, cwd=cwd)
    if result.returncode != 0:
        # pip writes some failures, such as pip check's, to stdout rather than stderr.
        output = '\n'.join(s for o in (result.stderr, result.stdout) if (s := o.strip()))
        command = shlex.join(_redact(arg) for arg in cmd)
        raise _RequirementsError(f'`{command}` failed:\n{output}\n')


def _redact(arg: str) -> str:
    """Hide the credentials in any URL in ``arg``, as pip does in its own output.

    A user with no password is hidden too, because it's usually a token.
    """

    def replace(match: re.Match[str]) -> str:
        if match['password'] is None:
            return f'{match["scheme"]}****@'
        return f'{match["scheme"]}{match["user"]}:****@'

    return re.sub(
        r'(?P<scheme>[a-z][a-z0-9+.-]*://)(?P<user>[^/@:\s]*)(?P<password>:[^/@\s]*)?@',
        replace,
        arg,
        flags=re.IGNORECASE,
    )


def charm_requirements(charm_root: pathlib.Path) -> _Requirements:
    """What the charm's build plugin would install.

    Raises:
        _RequirementsError: if the build plugin can't be found or isn't
            supported, a file the plugin names is missing, or ``uv export``
            fails.
    """
    plugin, part = detect_plugin(charm_root)
    directory = _build_directory(charm_root, part)
    path = charm_root / 'charmcraft.yaml'
    if plugin == 'uv':
        return _Requirements(directory, _uv_requirements(path, directory, part))
    return _Requirements(directory, _python_requirements(path, directory, part), check=True)


def detect_plugin(charm_root: pathlib.Path) -> tuple[str, Mapping[str, object]]:
    """Find the charm's build plugin, and the ``charmcraft.yaml`` part that uses it.

    Raises:
        _RequirementsError: if there's no ``charmcraft.yaml`` or it can't be
            read, or the plugin isn't supported. That includes the deprecated
            ``charm`` plugin, which charmcraft uses when ``charmcraft.yaml``
            has no ``parts``, charms that use an extension, and charms with
            more than one part that installs Python dependencies.
    """
    path = charm_root / 'charmcraft.yaml'
    try:
        charmcraft: object = yaml.safe_load(path.read_text()) or {}
    except FileNotFoundError:
        raise _RequirementsError(f'{charm_root} has no charmcraft.yaml.') from None
    except (OSError, yaml.YAMLError) as e:
        raise _RequirementsError(f'Could not read {path}: {e}') from None
    if not isinstance(charmcraft, dict):
        raise _RequirementsError(f'{path} is not a mapping.')
    charmcraft = cast('dict[str, object]', charmcraft)
    if extensions := charmcraft.get('extensions'):
        names = cast('list[object]', extensions) if isinstance(extensions, list) else [extensions]
        # The extension adds or changes the charm part, and its plugin depends on the base.
        raise _RequirementsError(
            f'{path} uses the {", ".join(map(str, names))} extension, which adds '
            "parts that aren't in charmcraft.yaml."
        )
    parts = charmcraft.get('parts')
    if not parts:
        raise _RequirementsError(f'{path} has no parts, so it uses the {_CHARM_PLUGIN_ADVICE}')
    if not isinstance(parts, dict):
        raise _RequirementsError(f"'parts' in {path} is not a mapping.")
    return _python_part(path, cast('dict[str, object]', parts))


def _python_part(path: pathlib.Path, parts: dict[str, object]) -> tuple[str, Mapping[str, object]]:
    """The one part that installs Python dependencies, and its plugin.

    Every part is checked, because charmcraft builds them all.
    """
    found: list[tuple[str, str, Mapping[str, object]]] = []
    unknown: list[str] = []
    for name, part in parts.items():
        if part is None:  # A part with no keys at all is null in YAML.
            part = {}
        if not isinstance(part, dict):
            raise _RequirementsError(f'Part {name!r} in {path} is not a mapping.')
        part = cast('dict[str, object]', part)
        plugin = part.get('plugin', name)  # A part's plugin defaults to its key.
        if plugin in _SUPPORTED_PLUGINS:
            found.append((name, plugin, part))
        elif plugin == 'charm':
            raise _RequirementsError(f'Part {name!r} in {path} uses the {_CHARM_PLUGIN_ADVICE}')
        elif plugin in _UNSUPPORTED_PLUGINS:
            raise _RequirementsError(
                f"Part {name!r} in {path} uses the {plugin} plugin, which isn't supported."
            )
        elif plugin not in _OTHER_PLUGINS:
            unknown.append(f'{name} ({plugin})')
    if unknown:
        raise _RequirementsError(
            f'Parts in {path} use plugins that might install Python dependencies: '
            f'{", ".join(unknown)}.'
        )
    if len(found) > 1:
        names = ', '.join(f'{name} ({plugin})' for name, plugin, _ in found)
        raise _RequirementsError(
            f'More than one part in {path} installs Python dependencies: {names}.'
        )
    if not found:
        raise _RequirementsError(f'No part in {path} uses the python or uv plugin.')
    _, plugin, part = found[0]
    return plugin, part


def _build_directory(charm_root: pathlib.Path, part: Mapping[str, object]) -> pathlib.Path:
    """Where charmcraft builds the part: its ``source``, or the ``source-subdir`` in it.

    A ``source`` may lead out of the charm, up to the root of the git repository
    it's in: charmcraft's experimental monorepo mode mounts the whole repository,
    and the charmcraft docs tell charms to use ``source: ../..`` with a
    ``source-subdir`` back to the charm. Nothing outside the repository is ever
    available to charmcraft, so that's refused here too.
    """
    source = str(part.get('source', '.'))
    if '://' in source or source.startswith('git@'):
        raise _RequirementsError(f"The part's source, {source}, isn't a local directory.")
    directory = (charm_root / source / str(part.get('source-subdir', ''))).resolve()
    charm_root = charm_root.resolve()
    repository = _repository_root(charm_root)
    if repository is None and not directory.is_relative_to(charm_root):
        raise _RequirementsError(
            f"The part's source is {directory}, which is outside the charm, and the charm "
            "isn't in a git repository, so charmcraft can't build it."
        )
    if repository is not None and not directory.is_relative_to(repository):
        raise _RequirementsError(
            f"The part's source is {directory}, which is outside the charm's git repository, "
            "so charmcraft can't build it."
        )
    if not directory.is_dir():
        raise _RequirementsError(f"The part's source, {directory}, isn't a directory.")
    return directory


def _repository_root(charm_root: pathlib.Path) -> pathlib.Path | None:
    """The root of the charm's git repository, or ``None`` if it isn't in one."""
    for directory in (charm_root, *charm_root.parents):
        if (directory / '.git').exists():
            return directory
    return None


def _python_requirements(
    path: pathlib.Path, directory: pathlib.Path, part: Mapping[str, object]
) -> tuple[str, ...]:
    """The arguments charmcraft's ``python`` plugin passes to ``pip install --no-deps``."""
    constraints = _list(path, part, 'python-constraints')
    requirements = _list(path, part, 'python-requirements')
    packages = _list(path, part, 'python-packages')
    for kind, names in ('constraints', constraints), ('requirements', requirements):
        for name in names:
            file = directory / name
            if not file.is_file():
                raise _RequirementsError(
                    f'The python plugin lists {name} as a {kind} file, but there is no {file}.'
                )
    return (
        *(f'--constraint={name}' for name in constraints),
        *(f'--requirement={name}' for name in requirements),
        *packages,
    )


def _list(path: pathlib.Path, part: Mapping[str, object], key: str) -> list[str]:
    """A list option of the part."""
    value = part.get(key, [])
    if not isinstance(value, list):
        raise _RequirementsError(f'{key!r} in {path} is not a list.')
    return [str(item) for item in cast('list[object]', value)]


def _uv_requirements(
    path: pathlib.Path, directory: pathlib.Path, part: Mapping[str, object]
) -> tuple[str, ...]:
    """The requirements ``uv export`` gives from the charm's lockfile."""
    extras = _list(path, part, 'uv-extras')
    groups = _list(path, part, 'uv-groups')
    if not (directory / 'uv.lock').exists():
        raise _RequirementsError(
            f'{directory} is built with the uv plugin but has no uv.lock. Run `uv lock` there.'
        )
    uv = shutil.which('uv')
    if uv is None:
        raise _RequirementsError(
            f'{directory} uses the uv plugin, but uv is not on PATH. '
            'Install uv (https://docs.astral.sh/uv/).'
        )
    cmd = [
        uv,
        'export',
        # charmcraft uses the lockfile as it is (UV_FROZEN), but testing with a stale
        # lockfile would test the charm with dependencies it no longer asks for.
        '--locked',
        '--no-hashes',
        '--no-header',
        '--no-annotate',
        '--format',
        'requirements-txt',
        # The options charmcraft's uv plugin passes to `uv sync`.
        '--no-dev',
        '--no-editable',
        # charmcraft passes `--no-install-project`: the charm's code is copied, not installed.
        '--no-emit-project',
        *(f'--no-emit-package={name}' for name in _OPS_DISTRIBUTIONS),
        *(f'--extra={extra}' for extra in extras),
        *(f'--group={group}' for group in groups),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, cwd=directory)
    if result.returncode != 0:
        output = result.stderr.strip()
        if '--locked' in output or 'needs to be updated' in output:
            raise _RequirementsError(
                f'The uv.lock in {directory} is out of date with its pyproject.toml. '
                'Run `uv lock` there.'
            )
        raise _RequirementsError(f'`uv export` failed in {directory}:\n{output}\n')
    return tuple(_parse_requirements(result.stdout))


def _parse_requirements(requirements: str) -> Iterator[str]:
    """The pip arguments in ``uv export``'s requirements-txt output.

    Each line is one requirement, with any path relative to the directory.
    """
    for line in requirements.splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        if line.startswith('-'):
            yield from shlex.split(line)
        else:
            yield line

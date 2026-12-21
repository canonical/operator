# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Fail unless every charm in the list passed, and really ran its tests.

Called by the charm-tests workflow after hyrum has run the charms:

    python check-results.py charms.csv results/

The results directory has, for each target, hyrum's saved results
(`unit.json`, and `unit-*.json` if it took more than one run) and a directory
of logs, one for each charm (`unit/`).

Hyrum's own exit code isn't enough here. It doesn't count a charm that is
missing the target, or that was never cloned, as a failure, and tox can exit
zero when pytest found no tests. Any of those would leave a charm in the list
that checks nothing.

As well as the columns that hyrum reads, each row of the list has:

    Charms   The directories in the repository that hold a charm, separated by
             spaces, or `.` for the root.
    Targets  The tox environments that have to pass, separated by spaces.
"""

from __future__ import annotations

import csv
import dataclasses
import json
import os
import pathlib
import re
import sys

# From pytest's summary line, such as `=== 49 passed, 2 warnings in 7.56s ===`.
_PASSED = re.compile(r'(\d+) passed\b')
_LOG_LINES = 80


@dataclasses.dataclass(frozen=True)
class Check:
    """What happened when one charm ran one target."""

    charm: str
    target: str
    problem: str
    tests: int | None
    log: pathlib.Path


def expected(charms_csv: pathlib.Path) -> list[tuple[str, str]]:
    """Return each (target, charm) that has to pass, with charms named as hyrum names them."""
    pairs: list[tuple[str, str]] = []
    with charms_csv.open(newline='') as file:
        for row in csv.DictReader(file):
            owner, name = row['Repository'].rstrip('/').split('/')[-2:]
            # Hyrum clones a branch other than the default into `<name>-<branch>`.
            branch = row['Branch (if not the default)']
            repo = f'{owner}/{name}-{branch}' if branch else f'{owner}/{name}'
            if not row['Charms'].split() or not row['Targets'].split():
                raise ValueError(f'{repo} needs at least one charm and one target')
            for target in row['Targets'].split():
                for charm in row['Charms'].split():
                    pairs.append((target, repo if charm == '.' else f'{repo}/{charm}'))
    return pairs


def check(target: str, charm: str, results: pathlib.Path) -> Check:
    """Check one charm's result for one target."""
    log = results / target / f'{charm.replace("/", "__")}.log'
    outcomes = [
        outcome
        for saved in [results / f'{target}.json', *sorted(results.glob(f'{target}-*.json'))]
        if saved.exists()
        for outcome in json.loads(saved.read_text())['outcomes']
        if outcome['repo'] == charm
    ]
    # A run that only covers some of the charms lists the others as skipped.
    outcomes.sort(key=lambda outcome: outcome['status'] == 'skipped')
    if not outcomes:
        return Check(charm, target, 'not run: is it still in the repository?', None, log)
    outcome = outcomes[0]
    if outcome['status'] != 'passed':
        reason = outcome['summary'] or outcome['error'] or outcome['skip_reason']
        problem = f'{outcome["status"]}: {reason}' if reason else outcome['status']
        return Check(charm, target, problem, None, log)
    if target != 'unit':
        return Check(charm, target, '', None, log)
    output = log.read_text(errors='replace') if log.exists() else ''
    tests = sum(int(count) for count in _PASSED.findall(output))
    return Check(charm, target, '' if tests else 'passed, but ran no tests', tests, log)


def report(checks: list[Check]) -> str:
    """Return a Markdown table of the results."""
    lines = ['| Charm | Target | Result | Tests |', '| --- | --- | --- | --- |']
    for c in checks:
        # The reason comes from the charm's own output.
        result = ' '.join(c.problem.split()).replace('|', '\\|') or 'passed'
        tests = '' if c.tests is None else c.tests
        lines.append(f'| {c.charm} | {c.target} | {result} | {tests} |')
    return '\n'.join(lines) + '\n'


def main(charms_csv: pathlib.Path, results: pathlib.Path) -> int:
    """Report on every charm, and return the exit code."""
    checks = [check(target, charm, results) for target, charm in expected(charms_csv)]
    failures = [c for c in checks if c.problem]
    for c in failures:
        print(f'::group::{c.charm} ({c.target}): the end of the log')
        if c.log.exists():
            print('\n'.join(c.log.read_text(errors='replace').splitlines()[-_LOG_LINES:]))
        else:
            print('There is no log.')
        print('::endgroup::')
    table = report(checks)
    print(table)
    if summary := os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(summary, 'a') as file:
            file.write(table)
    if not checks:
        print('::error::There are no charms in the list.')
        return 1
    if failures:
        print(f'::error::{len(failures)} of {len(checks)} checks failed.')
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main(pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])))

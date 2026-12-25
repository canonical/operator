# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Tests for check-results.py, which decides whether the charm tests passed.

`tox -e unit` runs this, because the unit environment names the file. To run
it on its own:

    uv run --group unit pytest .github/hyrum/test_check_results.py
"""

from __future__ import annotations

import importlib.util
import json
import pathlib
import sys
import types

import pytest

HERE = pathlib.Path(__file__).parent


def load(name: str) -> types.ModuleType:
    """Import one of this directory's scripts by file name."""
    spec = importlib.util.spec_from_file_location(name.replace('-', '_'), HERE / f'{name}.py')
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    # Dataclasses look their module up by name.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


check_results = load('check-results')

CHARMS = """\
Team,Repository,Branch (if not the default),Commit,Committed,Charms,Targets
A,https://github.com/canonical/one-operator,,abc,2026-12-18,.,unit static
B,https://github.com/canonical/many-operators,,def,2026-12-18,kubernetes machines,unit
"""
PASSING = {
    ('unit', 'canonical/one-operator'): '=== 12 passed, 3 warnings in 1.00s ===',
    ('unit', 'canonical/many-operators/kubernetes'): '=== 49 passed in 1.00s ===',
    ('unit', 'canonical/many-operators/machines'): '=== 1 failed, 46 passed in 1.00s ===',
    ('static', 'canonical/one-operator'): '0 errors, 0 warnings, 0 informations',
}


class Run:
    """The files that the workflow leaves for the script."""

    def __init__(self, path: pathlib.Path):
        self.charms = path / 'charms.csv'
        self.charms.write_text(CHARMS)
        self.results = path / 'results'
        self.outcomes = {key: self.outcome(key[1], 'passed') for key in PASSING}
        self.logs = dict(PASSING)

    @staticmethod
    def outcome(charm: str, status: str, **fields: str) -> dict[str, str]:
        return {'repo': charm, 'status': status, 'summary': '', 'error': '', 'skip_reason': ''} | (
            fields
        )

    def main(self) -> int:
        for target in ('unit', 'static'):
            (self.results / target).mkdir(parents=True)
            outcomes = [o for (t, _), o in self.outcomes.items() if t == target]
            (self.results / f'{target}.json').write_text(json.dumps({'outcomes': outcomes}))
        for (target, charm), log in self.logs.items():
            (self.results / target / f'{charm.replace("/", "__")}.log').write_text(log)
        return check_results.main(self.charms, self.results)


@pytest.fixture
def run(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> Run:
    monkeypatch.delenv('GITHUB_STEP_SUMMARY', raising=False)
    return Run(tmp_path)


def test_all_passed(
    run: Run,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
):
    summary = tmp_path / 'summary.md'
    monkeypatch.setenv('GITHUB_STEP_SUMMARY', str(summary))
    assert run.main() == 0
    assert '| canonical/many-operators/kubernetes | unit | passed | 49 |' in summary.read_text()
    assert '| canonical/one-operator | static | passed |  |' in summary.read_text()


@pytest.mark.parametrize('status', ['failed', 'no_target', 'skipped', 'timeout', 'patcher_error'])
@pytest.mark.parametrize('target', ['unit', 'static'])
def test_any_other_status_fails(
    run: Run, target: str, status: str, capsys: pytest.CaptureFixture[str]
):
    charm = 'canonical/one-operator'
    run.outcomes[target, charm] = run.outcome(charm, status, summary='a | b')
    assert run.main() == 1
    output = capsys.readouterr().out
    assert f'| {charm} | {target} | {status}: a \\| b |' in output
    # The log is there to read without downloading anything.
    assert PASSING[target, charm] in output


def test_a_branch_is_named_as_hyrum_names_its_checkout(run: Run):
    """Hyrum puts a branch other than the default in `<name>-<branch>`."""
    run.charms.write_text(CHARMS.replace('one-operator,,', 'one-operator,v2,'))
    for key in [key for key in run.outcomes if key[1] == 'canonical/one-operator']:
        renamed = (key[0], 'canonical/one-operator-v2')
        run.outcomes[renamed] = run.outcome(renamed[1], 'passed')
        run.logs[renamed] = run.logs.pop(key)
        del run.outcomes[key]
    assert run.main() == 0


def test_a_charm_that_was_not_run_fails(run: Run, capsys: pytest.CaptureFixture[str]):
    key = ('unit', 'canonical/many-operators/machines')
    del run.outcomes[key], run.logs[key]
    assert run.main() == 1
    assert 'canonical/many-operators/machines | unit | not run' in capsys.readouterr().out


@pytest.mark.parametrize('log', ['== no tests ran in 0.01s ==', '== 3 skipped in 0.01s ==', ''])
def test_a_pass_without_tests_fails(run: Run, log: str, capsys: pytest.CaptureFixture[str]):
    run.logs['unit', 'canonical/one-operator'] = log
    assert run.main() == 1
    assert 'passed, but ran no tests' in capsys.readouterr().out


@pytest.mark.parametrize(('status', 'code'), [('passed', 0), ('failed', 1)])
def test_a_second_run_of_a_target_counts(run: Run, status: str, code: int):
    """A partial run lists the charms that it left out as skipped, in either file."""
    charm = 'canonical/many-operators/machines'
    del run.outcomes['unit', charm]
    second = [run.outcome(charm, status), run.outcome('canonical/one-operator', 'skipped')]
    run.results.mkdir()
    (run.results / 'unit-common.json').write_text(json.dumps({'outcomes': second}))
    assert run.main() == code


@pytest.mark.parametrize(('status', 'code'), [('passed', 0), ('failed', 1)])
def test_a_skip_in_the_first_run_does_not_hide_the_second(run: Run, status: str, code: int):
    charm = 'canonical/many-operators/machines'
    run.outcomes['unit', charm] = run.outcome(charm, 'skipped')
    run.results.mkdir()
    (run.results / 'unit-common.json').write_text(
        json.dumps({'outcomes': [run.outcome(charm, status)]})
    )
    assert run.main() == code


@pytest.mark.parametrize('field', ['error', 'skip_reason'])
def test_the_problem_falls_back_from_the_summary(
    run: Run, field: str, capsys: pytest.CaptureFixture[str]
):
    charm = 'canonical/one-operator'
    run.outcomes['unit', charm] = run.outcome(charm, 'failed', **{field: 'what went wrong'})
    assert run.main() == 1
    assert f'| {charm} | unit | failed: what went wrong |' in capsys.readouterr().out


def test_missing_results_fail(run: Run):
    assert check_results.main(run.charms, run.results) == 1


def test_an_empty_list_fails(run: Run):
    run.charms.write_text(CHARMS.splitlines()[0] + '\n')
    assert run.main() == 1


def test_a_row_without_charms_is_an_error(run: Run):
    run.charms.write_text(CHARMS.replace('kubernetes machines', ''))
    with pytest.raises(ValueError, match='canonical/many-operators'):
        run.main()


def test_the_real_list_is_valid():
    pairs = check_results.expected(HERE / 'charms.csv')
    assert pairs
    assert len(set(pairs)) == len(pairs)

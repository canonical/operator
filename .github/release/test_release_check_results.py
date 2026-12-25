# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Tests for release-check-results.py, which reports on the release checks.

See test_update_release_versions.py for how the tests in this directory are run.
"""

from __future__ import annotations

import functools
import importlib.util
import json
import pathlib
import subprocess
import sys
import types
from typing import Any

import pytest


def load(name: str) -> types.ModuleType:
    """Import one of this directory's scripts by file name."""
    path = pathlib.Path(__file__).parent / f'{name}.py'
    spec = importlib.util.spec_from_file_location(name.replace('-', '_'), path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


results = load('release-check-results')

INTEGRATION, EXAMPLES, PROFILES = results.WORKFLOWS
# More failures than any number of attempts.
ATTEMPTS_FOREVER = 1_000


class Clock:
    """A clock that only moves when something sleeps."""

    def __init__(self):
        self.now = 0.0

    def __call__(self) -> float:
        """The time, in seconds."""
        return self.now

    def sleep(self, seconds: float):
        """Move the clock on."""
        self.now += seconds


def run(status: str = 'completed', conclusion: str = 'success') -> dict[str, Any]:
    """A run, as `gh run list` describes it."""
    return {
        'databaseId': 1,
        'status': status,
        'conclusion': conclusion,
        'url': 'https://run',
        'headSha': 'sha',
    }


def wait(find: Any, timeout: float = 10_000) -> tuple[dict[str, Any], float]:
    """Wait for the runs, and return them with how long that took."""
    clock = Clock()
    return results.wait_for_runs(find, timeout, clock=clock, sleep=clock.sleep), clock.now


def test_finished_runs_are_not_waited_for():
    """Runs that are done are returned straight away."""
    runs, waited = wait(lambda _: run())
    assert runs == dict.fromkeys(results.WORKFLOWS, run())
    assert waited == 0


def test_waits_for_a_run_to_finish():
    """A run is looked up again until it has finished."""
    looks = iter([run('queued', ''), run('in_progress', ''), run(conclusion='failure')])
    runs, waited = wait(lambda workflow: next(looks) if workflow == INTEGRATION else run())
    assert runs[INTEGRATION] == run(conclusion='failure')
    assert waited == 2 * results.INTERVAL


def test_a_missing_run_is_only_waited_for_briefly():
    """A workflow that the branch doesn't have doesn't hold up the report."""
    runs, waited = wait(lambda workflow: None if workflow == EXAMPLES else run())
    assert runs[EXAMPLES] is None
    assert waited == results.GRACE


def test_gives_up_on_a_run_that_does_not_finish():
    """At the timeout, an unfinished run is returned as it is."""
    runs, waited = wait(lambda _: run('in_progress', ''), timeout=600)
    assert runs[INTEGRATION]['status'] == 'in_progress'
    assert waited == 600


def test_a_failed_lookup_is_tried_again():
    """An error from GitHub doesn't end the wait."""
    outcomes = iter([subprocess.CalledProcessError(1, 'gh'), run()])

    def find(workflow: str):
        outcome = next(outcomes) if workflow == INTEGRATION else run()
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    runs, _ = wait(find)
    assert runs[INTEGRATION] == run()


def test_report():
    """Failed jobs are grouped by step, and compared with main."""
    comment = results.report(
        'release-prep-3.11.0',
        {INTEGRATION: run(conclusion='failure'), EXAMPLES: run(), PROFILES: None},
        {
            INTEGRATION: {
                'b (4.1/edge)': 'Prepare',
                'a (4.0/stable)': 'Test',
                'a (4.1/edge)': 'Prepare',
            }
        },
        {INTEGRATION: ('https://main', '2026-12-14', ['a (4.0/stable)'])},
    )
    assert (
        comment
        == """\
**Release checks on `release-prep-3.11.0`**

* [Integration tests](https://run): 3 jobs failed.
* [Example charm integration tests](https://run): passed.
* Charmcraft profile tests: no run on this branch.

Integration tests:

* Failed at `Prepare`:
  * `a (4.1/edge)`
  * `b (4.1/edge)`
* Failed at `Test`:
  * `a (4.0/stable)` (also failed in [the scheduled run on main on 2026-12-14](https://main))
"""
    )


@pytest.mark.parametrize(
    ('history', 'line'),
    [
        (['tested', 'base'], '* [Integration tests](https://tested): passed.\n'),
        # Somebody has pushed to the branch since the checks were started.
        (
            ['pushed', 'tested', 'base'],
            '* [Integration tests](https://tested): passed.'
            ' It ran on `tested`, and the branch has changed since.\n',
        ),
        # The release has been proposed again, and its checks haven't started.
        (['again', 'base'], '* Integration tests: no run on this branch.\n'),
    ],
)
def test_only_runs_of_the_branch_commits_are_reported(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, history: list[str], line: str
):
    """A run on an earlier commit counts, but not one from an earlier attempt."""
    listed = [
        {**run(conclusion='failure'), 'url': 'https://old', 'headSha': 'old-attempt'},
        {**run(), 'url': 'https://tested', 'headSha': 'tested'},
    ]
    clock = Clock()

    def gh(*args: str) -> str:
        if args[0] == 'api' and '/commits?' in args[1]:
            return ''.join(f'{sha}\n' for sha in history)
        return json.dumps(listed)

    wait_for_runs = functools.partial(results.wait_for_runs, clock=clock, sleep=clock.sleep)
    monkeypatch.setattr(results, 'wait_for_runs', wait_for_runs)
    assert line in run_main(monkeypatch, tmp_path, gh)


def release_gh(broken: str = '', times: int = ATTEMPTS_FOREVER) -> Any:
    """A gh for a release whose integration run failed in `a`, as on main.

    Any call whose arguments contain ``broken`` fails, the first ``times`` times.
    """
    failures = iter(range(times))

    def gh(*args: str) -> str:
        call = ' '.join(args)
        if broken and broken in call and next(failures, None) is not None:
            raise subprocess.CalledProcessError(1, 'gh')
        if args[0] == 'api' and '/commits?' in args[1]:
            return 'sha\n'
        if args[0] == 'api':
            step = {'name': 'Test', 'conclusion': 'failure'}
            return json.dumps({'name': 'a', 'conclusion': 'failure', 'steps': [step]}) + '\n'
        if '--branch main' in call:
            return json.dumps([
                {
                    **run(conclusion='failure'),
                    'databaseId': 2,
                    'url': 'https://main',
                    'createdAt': '2026-12-14T07:50:16Z',
                }
            ])
        return json.dumps([run(conclusion='failure') if INTEGRATION in call else run()])

    return gh


def run_main(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, gh: Any) -> str:
    """Run the script with a fake gh, without waiting, and return the comment."""
    output = tmp_path / 'comment.md'
    monkeypatch.setattr(results, 'gh', gh)
    monkeypatch.setattr(results.time, 'sleep', lambda _: None)
    monkeypatch.setattr(
        sys,
        'argv',
        ['release-check-results.py', '--repo', 'o/r', '--branch', 'b', '--output', str(output)],
    )
    results.main()
    return output.read_text()


def test_a_lookup_after_the_wait_is_tried_again(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
):
    """One error from GitHub after the wait doesn't change the report."""
    comment = run_main(monkeypatch, tmp_path, release_gh('runs/1/jobs', times=1))
    assert '* [Integration tests](https://run): 1 job failed.\n' in comment
    assert '(also failed in [the scheduled run on main on 2026-12-14](https://main))' in comment


def test_jobs_that_cannot_be_listed_still_leave_a_report(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
):
    """The run is still reported when its jobs can't be listed."""
    comment = run_main(monkeypatch, tmp_path, release_gh('runs/1/jobs'))
    assert (
        "* [Integration tests](https://run): finished as `failure`, but its jobs couldn't be"
        ' listed.\n'
    ) in comment


@pytest.mark.parametrize(
    'broken',
    [
        '--branch main',
        # The run on main is found, but its jobs can't be listed.
        'runs/2/jobs',
    ],
)
def test_main_that_cannot_be_compared_with_still_leaves_a_report(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, broken: str
):
    """The failed jobs are still reported when main can't be compared with."""
    comment = run_main(monkeypatch, tmp_path, release_gh(broken))
    assert '* Failed at `Test`:\n  * `a`\n' in comment
    assert "Couldn't compare with the last scheduled run on main." in comment


def test_a_deleted_branch_is_reported_by_its_name(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
):
    """Without the branch's commits, its runs are still reported, with a warning."""
    comment = run_main(monkeypatch, tmp_path, release_gh('/commits?'))
    assert "Couldn't find the commits of `b`, so these may include runs from an earlier" in comment
    assert '* [Integration tests](https://run): 1 job failed.\n' in comment


def test_a_run_that_cannot_be_looked_up_is_not_called_missing():
    """A failed lookup isn't reported as the branch having no run."""

    def find(workflow: str):
        if workflow == EXAMPLES:
            raise subprocess.CalledProcessError(1, 'gh')
        return run()

    clock = Clock()
    lookup_failed: set[str] = set()
    runs = results.wait_for_runs(
        find, 10_000, clock=clock, sleep=clock.sleep, lookup_failed=lookup_failed
    )
    assert lookup_failed == {EXAMPLES}
    comment = results.report('b', runs, {}, {}, lookup_failed=lookup_failed)
    assert "* Example charm integration tests: couldn't look up its run.\n" in comment


@pytest.mark.parametrize(
    ('outcome', 'text'),
    [
        (run('in_progress', ''), 'still running when this was written.'),
        (run(conclusion='cancelled'), 'finished as `cancelled`, with no failed job to point at.'),
    ],
)
def test_report_without_failed_jobs(outcome: dict[str, Any], text: str):
    """A run can be unsuccessful without a job that failed."""
    comment = results.report('branch', {INTEGRATION: outcome}, {INTEGRATION: {}}, {})
    assert f'* [Integration tests](https://run): {text}\n' in comment

#!/usr/bin/env python3
# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Wait for the checks that propose-release starts, and write up their results.

The integration tests and charmcraft profile tests run on the release branch
rather than on the pull request, so their results don't show up among its
checks. This waits for the newest run of each, and writes one comment that says
which jobs failed, at which step, and whether the same job also failed in the
last scheduled run on main.

It only reads from GitHub, with the `gh` CLI. Posting the comment is left to the
workflow.
"""

from __future__ import annotations

import argparse
import functools
import json
import pathlib
import subprocess
import sys
import time
from collections.abc import Callable, Collection, Sequence
from typing import Any, TypeVar

# The workflows that propose-release starts on the release branch, and what to
# call them. A maintenance branch may not have them all.
WORKFLOWS = {
    'integration.yaml': 'Integration tests',
    'example-charm-integration-tests.yaml': 'Example charm integration tests',
    'charmcraft-profile-tests.yaml': 'Charmcraft profile tests',
}
FAILED = ('failure', 'timed_out', 'cancelled', 'startup_failure')

# A run takes a moment to be listed after it's started, so a workflow with no
# run is only reported as missing after this many seconds.
GRACE = 180
INTERVAL = 60
# How many times to ask GitHub before giving up, outside the wait for the runs.
ATTEMPTS = 3

Run = dict[str, Any]
T = TypeVar('T')


def gh(*args: str) -> str:
    """Run the gh CLI and return what it prints."""
    return subprocess.run(['gh', *args], check=True, text=True, stdout=subprocess.PIPE).stdout


def newest_run(
    repo: str,
    workflow: str,
    branch: str,
    event: str,
    *extra: str,
    commits: Collection[str] | None = None,
) -> Run | None:
    """The newest run of a workflow on a branch, or None if there isn't one.

    With ``commits``, only a run of one of those commits counts.
    """
    runs = json.loads(
        gh(
            *('run', 'list', '--repo', repo, '--workflow', workflow, '--branch', branch),
            *('--event', event, '--limit', '20', *extra),
            *('--json', 'databaseId,status,conclusion,url,createdAt,headSha'),
        )
    )
    return next((run for run in runs if commits is None or run['headSha'] in commits), None)


def retry(call: Callable[[], T], attempts: int = ATTEMPTS) -> T:
    """Call, trying again after an error from GitHub, and raise the last error."""
    try:
        return call()
    except subprocess.CalledProcessError as e:
        if attempts <= 1:
            raise
        print(f"Couldn't ask GitHub, trying again: {e}", file=sys.stderr)
        time.sleep(INTERVAL)
        return retry(call, attempts - 1)


def branch_commits(repo: str, branch: str) -> list[str]:
    """The SHAs of a branch's latest 100 commits, newest first."""
    return gh(
        'api', f'repos/{repo}/commits?sha={branch}&per_page=100', '--jq', '.[].sha'
    ).splitlines()


def failed_jobs(repo: str, run: Run) -> dict[str, str]:
    """The jobs that failed in a run's latest attempt, and the step each failed at."""
    lines = gh(
        'api',
        '--paginate',
        f'repos/{repo}/actions/runs/{run["databaseId"]}/jobs?per_page=100',
        '--jq',
        '.jobs[] | {name, conclusion, steps} | tojson',
    ).splitlines()
    failed: dict[str, str] = {}
    for job in map(json.loads, lines):
        if job['conclusion'] in FAILED:
            steps = [s['name'] for s in job['steps'] or () if s['conclusion'] in FAILED]
            failed[job['name']] = steps[0] if steps else ''
    return failed


def wait_for_runs(
    find: Callable[[str], Run | None],
    timeout: float,
    *,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    lookup_failed: set[str] | None = None,
) -> dict[str, Run | None]:
    """Wait until every workflow's run is done, and return the runs.

    A run that's still going after ``timeout`` seconds is returned as it is. A
    failure to ask GitHub is tried again, since one shouldn't lose hours of
    waiting. The workflows whose last lookup failed are added to
    ``lookup_failed``, so that one with no run isn't reported as having none.
    """
    if lookup_failed is None:
        lookup_failed = set()
    start = clock()
    runs: dict[str, Run | None] = dict.fromkeys(WORKFLOWS)
    while True:
        for workflow, run in runs.items():
            if run is None or run['status'] != 'completed':
                try:
                    runs[workflow] = find(workflow) or run
                except subprocess.CalledProcessError as e:
                    print(f"Couldn't look up {workflow}: {e}", file=sys.stderr)
                    lookup_failed.add(workflow)
                else:
                    lookup_failed.discard(workflow)
        waited = clock() - start
        waiting = [
            workflow
            for workflow, run in runs.items()
            if (waited < GRACE if run is None else run['status'] != 'completed')
        ]
        if not waiting or waited >= timeout:
            return runs
        print(f'Waiting for {", ".join(waiting)}', file=sys.stderr)
        sleep(INTERVAL)


def failure_lines(
    failed: dict[str, str], on_main: Sequence[str], main_url: str, main_date: str
) -> list[str]:
    """A bullet for each step that jobs failed at, with those jobs under it."""
    by_step: dict[str, list[str]] = {}
    for job, step in failed.items():
        by_step.setdefault(step, []).append(job)
    lines: list[str] = []
    for step, jobs in by_step.items():
        lines.append(f'* Failed at `{step}`:' if step else '* Failed outside of a step:')
        for job in sorted(jobs):
            also = f' (also failed in [the scheduled run on main on {main_date}]({main_url}))'
            lines.append(f'  * `{job}`{also if job in on_main else ""}')
    return lines


def report(
    branch: str,
    runs: dict[str, Run | None],
    failures: dict[str, dict[str, str] | None],
    main: dict[str, tuple[str, str, Sequence[str]]],
    *,
    lookup_failed: Collection[str] = (),
    main_failed: Collection[str] = (),
    commits: Sequence[str] | None = (),
) -> str:
    """The comment, in Markdown.

    Args:
        branch: The release branch.
        runs: Each workflow's run on that branch.
        failures: For each workflow that failed, its failed jobs and their steps,
            or None if they couldn't be listed.
        main: For each workflow with a scheduled run on main, the last one's URL,
            the date it started, and the jobs that failed in it.
        lookup_failed: The workflows whose run couldn't be looked up.
        main_failed: The workflows whose last scheduled run on main couldn't be
            looked up.
        commits: The branch's commits, newest first, or None if they couldn't be
            found, and the runs were found by the branch's name alone.
    """
    lines = [f'**Release checks on `{branch}`**', '']
    if commits is None:
        lines += [
            f"Couldn't find the commits of `{branch}`, so these may include runs from an earlier"
            ' attempt at this release.',
            '',
        ]
    for workflow, run in runs.items():
        title = WORKFLOWS[workflow]
        if run is None and workflow in lookup_failed:
            lines.append(f"* {title}: couldn't look up its run.")
            continue
        if run is None:
            lines.append(f'* {title}: no run on this branch.')
            continue
        failed = failures.get(workflow, {})
        if run['status'] != 'completed':
            result = 'still running when this was written.'
        elif run['conclusion'] == 'success':
            result = 'passed.'
        elif failed is None:
            result = f"finished as `{run['conclusion']}`, but its jobs couldn't be listed."
        elif failed:
            result = f'{len(failed)} {"job" if len(failed) == 1 else "jobs"} failed.'
        else:
            result = f'finished as `{run["conclusion"]}`, with no failed job to point at.'
        # Somebody may have fixed the changelog, for example, since the checks
        # were started.
        if commits and run['headSha'] != commits[0]:
            result += f' It ran on `{run["headSha"][:7]}`, and the branch has changed since.'
        lines.append(f'* [{title}]({run["url"]}): {result}')
    for workflow, failed in failures.items():
        if failed:
            url, date, on_main = main.get(workflow, ('', '', ()))
            lines += [
                '',
                f'{WORKFLOWS[workflow]}:',
                '',
                *failure_lines(failed, on_main, url, date),
            ]
            if workflow in main_failed:
                lines += ['', "Couldn't look up the last scheduled run on main to compare with."]
    return '\n'.join(lines) + '\n'


def main():
    """Wait for the runs on the release branch, and write the comment to a file."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo', required=True, help='The repository, as OWNER/NAME.')
    parser.add_argument('--branch', required=True, help='The release branch.')
    parser.add_argument('--output', required=True, type=pathlib.Path)
    parser.add_argument('--timeout-minutes', type=float, default=300)
    args = parser.parse_args()

    # Only runs of the branch's own commits count. A release that's proposed
    # again reuses the branch name, and the newest run listed for it may still be
    # one from the last attempt. An earlier commit is fine, since the branch may
    # have been pushed to after the checks were started.
    # A branch that has been deleted has no commits, but its runs are still
    # there, so they're found by its name alone, and the report says so.
    try:
        commits = retry(functools.partial(branch_commits, args.repo, args.branch))
    except subprocess.CalledProcessError:
        commits = None
    lookup_failed: set[str] = set()
    runs = wait_for_runs(
        lambda workflow: newest_run(
            args.repo, workflow, args.branch, 'workflow_dispatch', commits=commits
        ),
        args.timeout_minutes * 60,
        lookup_failed=lookup_failed,
    )
    # From here on, an error from GitHub leaves something out of the report
    # rather than losing it, and with it the hours spent waiting.
    failures: dict[str, dict[str, str] | None] = {}
    on_main: dict[str, tuple[str, str, Sequence[str]]] = {}
    main_failed: set[str] = set()
    for workflow, run in runs.items():
        if run is None or run['status'] != 'completed' or run['conclusion'] == 'success':
            continue
        try:
            failures[workflow] = retry(functools.partial(failed_jobs, args.repo, run))
        except subprocess.CalledProcessError:
            failures[workflow] = None
            continue
        find_last = functools.partial(
            newest_run, args.repo, workflow, 'main', 'schedule', '--status', 'completed'
        )
        try:
            last = retry(find_last)
            if last is not None:
                failed_on_main = retry(functools.partial(failed_jobs, args.repo, last))
                date = last['createdAt'][:10]
                on_main[workflow] = (last['url'], date, list(failed_on_main))
        except subprocess.CalledProcessError:
            main_failed.add(workflow)
    comment = report(
        args.branch,
        runs,
        failures,
        on_main,
        lookup_failed=lookup_failed,
        main_failed=main_failed,
        commits=commits,
    )
    args.output.write_text(comment)


if __name__ == '__main__':
    main()

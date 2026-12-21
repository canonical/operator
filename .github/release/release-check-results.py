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
import json
import pathlib
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from typing import Any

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

Run = dict[str, Any]


def gh(*args: str) -> str:
    """Run the gh CLI and return what it prints."""
    return subprocess.run(['gh', *args], check=True, text=True, stdout=subprocess.PIPE).stdout


def newest_run(repo: str, workflow: str, branch: str, event: str, *extra: str) -> Run | None:
    """The newest run of a workflow on a branch, or None if there isn't one."""
    runs = json.loads(
        gh(
            *('run', 'list', '--repo', repo, '--workflow', workflow, '--branch', branch),
            *('--event', event, '--limit', '1', *extra),
            *('--json', 'databaseId,status,conclusion,url'),
        )
    )
    return runs[0] if runs else None


def head_commit(repo: str, branch: str) -> str:
    """The SHA of the commit at the tip of a branch."""
    return gh('api', f'repos/{repo}/commits/{branch}', '--jq', '.sha').strip()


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
) -> dict[str, Run | None]:
    """Wait until every workflow's run is done, and return the runs.

    A run that's still going after ``timeout`` seconds is returned as it is. A
    failure to ask GitHub is tried again, since one shouldn't lose hours of
    waiting.
    """
    start = clock()
    runs: dict[str, Run | None] = dict.fromkeys(WORKFLOWS)
    while True:
        for workflow, run in runs.items():
            if run is None or run['status'] != 'completed':
                try:
                    runs[workflow] = find(workflow) or run
                except subprocess.CalledProcessError as e:
                    print(f"Couldn't look up {workflow}: {e}", file=sys.stderr)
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


def failure_lines(failed: dict[str, str], on_main: Sequence[str], main_url: str) -> list[str]:
    """A bullet for each step that jobs failed at, with those jobs under it."""
    by_step: dict[str, list[str]] = {}
    for job, step in failed.items():
        by_step.setdefault(step, []).append(job)
    lines: list[str] = []
    for step, jobs in by_step.items():
        lines.append(f'* Failed at `{step}`:' if step else '* Failed outside of a step:')
        for job in sorted(jobs):
            also = f' (also failed in [the last scheduled run on main]({main_url}))'
            lines.append(f'  * `{job}`{also if job in on_main else ""}')
    return lines


def report(
    branch: str,
    runs: dict[str, Run | None],
    failures: dict[str, dict[str, str]],
    main: dict[str, tuple[str, Sequence[str]]],
) -> str:
    """The comment, in Markdown.

    Args:
        branch: The release branch.
        runs: Each workflow's run on that branch.
        failures: For each workflow that failed, its failed jobs and their steps.
        main: For each workflow with a scheduled run on main, the last one's URL
            and the jobs that failed in it.
    """
    lines = [f'**Integration and profile tests on `{branch}`**', '']
    for workflow, run in runs.items():
        title = WORKFLOWS[workflow]
        if run is None:
            lines.append(f'* {title}: no run on this branch.')
            continue
        failed = failures.get(workflow, {})
        if run['status'] != 'completed':
            result = 'still running when this was written.'
        elif run['conclusion'] == 'success':
            result = 'passed.'
        elif failed:
            result = f'{len(failed)} {"job" if len(failed) == 1 else "jobs"} failed.'
        else:
            result = f'finished as `{run["conclusion"]}`, with no failed job to point at.'
        lines.append(f'* [{title}]({run["url"]}): {result}')
    for workflow, failed in failures.items():
        if failed:
            url, on_main = main.get(workflow, ('', ()))
            lines += ['', f'{WORKFLOWS[workflow]}:', '', *failure_lines(failed, on_main, url)]
    return '\n'.join(lines) + '\n'


def main():
    """Wait for the runs on the release branch, and write the comment to a file."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo', required=True, help='The repository, as OWNER/NAME.')
    parser.add_argument('--branch', required=True, help='The release branch.')
    parser.add_argument('--output', required=True, type=pathlib.Path)
    parser.add_argument('--timeout-minutes', type=float, default=300)
    args = parser.parse_args()

    # Only runs of the branch's current commit count. A release that's proposed
    # again reuses the branch name, and the newest run listed for it may still be
    # one from the last attempt.
    commit = head_commit(args.repo, args.branch)
    runs = wait_for_runs(
        lambda workflow: newest_run(
            args.repo, workflow, args.branch, 'workflow_dispatch', '--commit', commit
        ),
        args.timeout_minutes * 60,
    )
    failures: dict[str, dict[str, str]] = {}
    on_main: dict[str, tuple[str, Sequence[str]]] = {}
    for workflow, run in runs.items():
        if run is None or run['status'] != 'completed' or run['conclusion'] == 'success':
            continue
        failures[workflow] = failed_jobs(args.repo, run)
        last = newest_run(args.repo, workflow, 'main', 'schedule', '--status', 'completed')
        if last is not None:
            on_main[workflow] = (last['url'], list(failed_jobs(args.repo, last)))
    args.output.write_text(report(args.branch, runs, failures, on_main))


if __name__ == '__main__':
    main()

# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Work out which version to release, and write its changelog entry.

Called by the propose-release workflow, from its own checkout of the default
branch, with the branch being released as the working directory. Everything
it needs comes from the environment the workflow sets:

    BRANCH         The branch being released.
    VERSION_INPUT  An explicit version, or empty to infer one from the commits.
    DRY_RUN        'true' when nothing is going to be pushed.
    CHANGELOG      The uvx `--from` spec for the team's changelog tool.
    GH_TOKEN       A token for the GitHub API, for this script's `gh api`
                   calls and for the changelog tool's pull request author
                   lookups.

It also reads `$RUNNER_TEMP/public-api.txt`, which an earlier step writes.

It writes the changelog entry for the commits since the last tag to
`$RUNNER_TEMP/changes-entry.md`, for the later steps, and any changes left out
of the entry to `$RUNNER_TEMP/left-out.md`, for the pull request's description
and the run summary. It sets `previous`, `version`, `newest` and `date` (the
entry's date) as step outputs.
Every refusal is a workflow error annotation and a non-zero exit.
"""

from __future__ import annotations

import datetime
import json
import os
import pathlib
import re
import subprocess
import sys
import typing
import zoneinfo

# What `changes-entry` prints to stderr in front of the title of a change that
# has `Changelog: none` in its description.
LEFT_OUT = 'changelog: left out, as its description asks: '


def run(*args: str, input: str | None = None) -> str:
    """Run a command and return its stdout, leaving stderr to reach the log."""
    return subprocess.run(args, input=input, stdout=subprocess.PIPE, text=True, check=True).stdout


def succeeds(*args: str) -> bool:
    """Run a command quietly and say whether it exited zero."""
    return subprocess.run(args, capture_output=True).returncode == 0


def fail(message: str) -> typing.NoReturn:
    """Report an error annotation on the workflow run, and stop."""
    print(f'::error::{message}')
    sys.exit(1)


def backports(repository: str, log: str, runner_temp: pathlib.Path) -> pathlib.Path:
    """Fetch the commits of each pull request in the range, for the changelog tool.

    A maintenance branch takes its fixes from main as one squash-merged pull
    request of cherry-picks, which leaves a single subject in the git log.
    The pull request's own commits still have the cherry-picks' subjects,
    and the changelog tool uses them to list the fixes individually. A pull
    request whose commits can't be fetched is listed as one line, as it would
    be without this, rather than stopping the release.
    """
    commits: dict[str, list[dict[str, str]]] = {}
    for number in sorted(set(re.findall(r'\(#(\d+)\)$', log, re.MULTILINE)), key=int):
        endpoint = f'repos/{repository}/pulls/{number}/commits'
        try:
            pages = json.loads(run('gh', 'api', '--paginate', '--slurp', endpoint))
        except subprocess.CalledProcessError:
            print(
                f"::warning::Couldn't fetch the commits of #{number}, so it is listed as one line."
            )
            continue
        listed = [commit for page in pages for commit in page]
        commits[number] = [
            {
                'name': c['commit']['author']['name'],
                'email': c['commit']['author']['email'],
                'subject': c['commit']['message'].partition('\n')[0],
            }
            for c in listed
        ]
    path = runner_temp / 'backports.json'
    path.write_text(json.dumps(commits))
    return path


def newest_release() -> str:
    """The highest X.Y.Z release tag in the repository, from any branch."""
    tags = run('git', 'tag', '--list', '[0-9]*.[0-9]*.[0-9]*', '--sort=-v:refname').split()
    return next((tag for tag in tags if re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', tag)), '')


def left_out(stderr: str) -> str:
    """The changes that `changes-entry` says it left out, as a Markdown list."""
    subjects = [
        line.removeprefix(LEFT_OUT) for line in stderr.splitlines() if line.startswith(LEFT_OUT)
    ]
    return ''.join(f'* {subject}\n' for subject in subjects)


def main() -> None:
    """Pick the version, check it can be released, and write its entry."""
    branch = os.environ['BRANCH']
    version_input = os.environ['VERSION_INPUT']
    dry_run = os.environ['DRY_RUN'] == 'true'
    changelog = os.environ['CHANGELOG']
    repository = os.environ['GITHUB_REPOSITORY']
    runner_temp = pathlib.Path(os.environ['RUNNER_TEMP'])
    tool = ('uvx', '--from', changelog, 'changelog')

    # The last tag on this branch, and not the version in ops/version.py:
    # between releases that file holds the guess the post-release bump left
    # behind. The tag is also where the changelog range starts, so the two
    # cannot drift apart.
    try:
        previous = run(
            'git', 'describe', '--tags', '--abbrev=0', '--match', '[0-9]*.[0-9]*.[0-9]*', 'HEAD'
        ).strip()
    except subprocess.CalledProcessError:
        fail(f'No release tag in the history of {branch} to count from.')
    print(f'Last tag on {branch}: {previous}')

    log_format = run(*tool, 'git-log-format').strip()
    log = run(
        'git', 'log', '--reverse', '--no-merges', f'--format={log_format}', f'{previous}..HEAD'
    )
    if version_input:
        # An explicit version is used as it stands, with no inference: it is
        # the escape hatch for everything below that would otherwise refuse.
        version = version_input
        if not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+((a|b|rc)[0-9]+)?', version):
            fail(f"'{version}' is not X.Y.Z or X.Y.Z{{a,b,rc}}N.")
    else:
        # `next-version` prints `version=` and `size=` lines, so the size the
        # maintenance check reads is the one the version was worked out from.
        output = dict(
            line.split('=', 1)
            for line in run(*tool, 'next-version', '--previous', previous, input=log).splitlines()
        )
        version, size = output['version'], output['size']
        print(f'The commits since {previous} are a {size} release.')
        # A feature or a breaking change on a maintenance branch has been put
        # on the wrong branch, and a patch release is not the place to find
        # that out quietly.
        if branch.endswith('-maintenance') and size != 'patch':
            fail(
                f'The commits since {previous} on {branch} are a {size} release: a feature or a breaking change has landed on a maintenance branch. Fix that, or pass an explicit version if this is really intended.'
            )

    if succeeds('git', 'rev-parse', '-q', '--verify', f'refs/tags/{version}'):
        if version_input:
            fail(f'{version} is already tagged.')
        # Inferred, the version can only be taken already if its tag is
        # somewhere this branch can't see: 3.8.3 was released from
        # 3.8-maintenance, so on main the last tag was still 3.8.2 and a patch
        # release came out as 3.8.3 again. Which version main should release
        # next is a person's call.
        fail(
            f"The commits since {previous} make this {version}, but {version} is already tagged outside {branch}'s history (it was probably released from a maintenance branch). Run this again with an explicit version."
        )

    # Checked here rather than at the push, so that a leftover branch costs
    # nothing: everything after this check writes files and spends a model
    # call. A dry run never pushes, so a leftover branch doesn't block one.
    if not dry_run and succeeds(
        'gh', 'api', f'repos/{repository}/git/ref/heads/release-prep-{version}'
    ):
        fail(
            f'A release-prep-{version} branch already exists. Delete it, or finish the pull request that goes with it, before proposing {version} again.'
        )

    # Only a maintenance branch takes batches of cherry-picks, and it has few
    # enough pull requests that asking about each one costs nothing.
    extra: tuple[str, ...] = ()
    if branch.endswith('-maintenance'):
        subjects = run('git', 'log', '--no-merges', '--format=%s', f'{previous}..HEAD')
        extra = ('--backports', str(backports(repository, subjects, runner_temp)))
    # The changelog tool dates the entry in UTC unless told otherwise, and
    # our releases are run from New Zealand, Australia and China. In UTC, an
    # NZ or Australian morning is still the previous day: 2.23.7 was proposed
    # at 11:38 on 7 December in New Zealand, and its entry said 6 December.
    # New Zealand's date is also Australia's and China's for all of the
    # working day.
    today = datetime.datetime.now(zoneinfo.ZoneInfo('Pacific/Auckland')).date()
    # A git log only has a handle for someone who commits from a no-reply
    # address, so the contributors are credited by their pull request's login.
    result = subprocess.run(
        [
            *tool,
            'changes-entry',
            '--repo',
            repository,
            '--tag',
            version,
            '--github-logins',
            '--date',
            today.isoformat(),
            # What ops exports, from an earlier step, so that the names in it get
            # backticks. The file is empty if that step failed.
            '--public-api',
            str(runner_temp / 'public-api.txt'),
            *extra,
        ],
        input=log,
        capture_output=True,
        text=True,
    )
    # Still in the log, and before the check, so that it says why this failed.
    print(result.stderr, end='', file=sys.stderr)
    result.check_returncode()
    entry = result.stdout
    (runner_temp / 'changes-entry.md').write_text(entry)
    (runner_temp / 'left-out.md').write_text(left_out(result.stderr))
    print(entry, end='')

    count = run('git', 'rev-list', '--count', f'{previous}..HEAD').strip()
    print(f'Releasing {version}, from the {count} commits since {previous}.')
    with open(os.environ['GITHUB_OUTPUT'], 'a') as f:
        f.write(f'previous={previous}\nversion={version}\nnewest={newest_release()}\n')
        # The versions table is dated by a later step, which must use the same
        # date as the changelog entry.
        f.write(f'date={today.isoformat()}\n')


if __name__ == '__main__':
    main()

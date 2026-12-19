# Copyright 2024 Canonical Ltd.

"""Updates pinned versions of charms in tests."""

import csv
import logging
import os
import sys

from httpx import Client

logger = logging.getLogger(__name__)

github = Client(
    base_url='https://api.github.com/repos',
    headers={
        'Authorization': f'token {os.getenv("GITHUB_TOKEN")}',
        'Accept': 'application/vnd.github.v3+json',
    },
)


def update_charm_pins(charm_list):
    """Pin each charm in the CSV to the latest commit of its branch."""
    with open(charm_list, newline='') as file:
        reader = csv.DictReader(file)
        columns = reader.fieldnames
        rows = list(reader)

    for row in rows:
        charm_repo = '/'.join(row['Repository'].rstrip('/').split('/')[-2:])
        # Without a branch, this is the repository's default branch.
        branch = row['Branch (if not the default)']
        params = {'per_page': 1} | ({'sha': branch} if branch else {})
        response = github.get(f'{charm_repo}/commits', params=params, follow_redirects=True)
        commit = response.raise_for_status().json()[0]
        logger.info('%s: %s -> %s', charm_repo, row['Commit'], commit['sha'])
        row['Commit'] = commit['sha']
        row['Committed'] = commit['commit']['committer']['date']

    with open(charm_list, 'w', newline='') as file:
        writer = csv.DictWriter(file, fieldnames=columns, lineterminator='\n')
        writer.writeheader()
        writer.writerows(rows)


if __name__ == '__main__':
    logging.basicConfig(level='INFO')
    update_charm_pins(sys.argv[1])

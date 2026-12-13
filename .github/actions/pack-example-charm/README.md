# Pack Example Charm

This is a composite action for packing our [example charms](../../../examples/).

Inputs:

- `charm-dir` - The path of the charm, relative to the repository root.
- `patch-ops` - Whether to point the charm's `ops` dependency at the current commit.

The charm must either have no lock file or have an up-to-date lock file. The action fails if the charm has a stale lock file.

uv and Charmcraft must be available on the runner.

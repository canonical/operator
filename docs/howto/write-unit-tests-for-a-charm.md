(write-unit-tests-for-a-charm)=
# How to write unit tests for a charm

See also: [](#testing)

## Set up your environment

First of all, install the Ops testing framework and pytest. To do this in a virtual environment while we're developing, use `pip` or a different package manager. For example:

```
pip install 'ops[testing]' pytest
```

Or using `pyproject.toml`:

```toml
[dependency-groups]
unit = [
  "ops[testing]",
  "pytest",
]
```

## Create the charm and test files

So that we have a charm to test, declare a placeholder charm type in `src/charm.py`:

```python
import ops


class MyCharm(ops.CharmBase):
    pass
```

Then open a new `tests/unit/test_foo.py` file for the test code and import the [`ops.testing`](ops_testing) framework:

```python
import ops
from ops import testing
```

## Write a test

To write a test function, use a `Context` object to encapsulate the charm type (`MyCharm`) and any necessary metadata. The test should then define the initial `State` and call `Context.run` with an `event` and initial `State`.

This follows the typical test structure:

- Arrange inputs, mock necessary functions/system calls, and initialise the charm
- Act by calling `Context.run`
- Assert expected outputs or function calls.

For example, suppose that `MyCharm` uses [`Container.push`](ops.Container.push) to write a YAML config file on the pebble-ready event:

```python
def _on_pebble_ready(self, event: ops.PebbleReadyEvent):
    container = event.workload
    container.push('/etc/config.yaml', 'message: Hello, world!', make_dirs=True)
    # ...
```

A test for this behaviour might look like:

```python
import yaml
from ops import testing

from charm import MyCharm


def test_pebble_ready_writes_config_file():
    """Test that on pebble-ready, a config file is written."""
    # Arrange: setting up the inputs
    ctx = testing.Context(MyCharm)
    container = testing.Container(name='workload', can_connect=True)
    state_in = testing.State(
        containers=[container],
        leader=True,
    )

    # Act:
    state_out = ctx.run(ctx.on.pebble_ready(container=container), state_in)

    # Assert:
    container_fs = state_out.get_container('workload').get_filesystem(ctx)
    cfg_file = container_fs / 'etc' / 'config.yaml'
    config = yaml.safe_load(cfg_file.read_text())
    assert config['message'] == 'Hello, world!'
```

```{note}

If you prefer to use unittest, you should rewrite this as a method of a `TestCase` subclass.

```

See more: [`State`](ops.testing.State), [`Context`](ops.testing.Context)

To start with a `State` that has components based on the charm's metadata, use the `State.from_context` method. For example, with this `charmcraft.yaml` file:

```yaml
type: charm
name: my-charm
summary: A charm to test.
description: A charm to test.
containers:
  workload:
    resource: workload-image
peers:
  group-chat:
    interface: gossip
```

Using `State.from_context` will automatically add in a `testing.Container`, and a `testing.PeerRelation` unless you pass one. For example:

```python
def test_peer_changed():
    ctx = testing.Context(MyCharm)
    peer = testing.PeerRelation('group-chat', peers_data={1: {}})
    # We can pass in all of the arguments for `State()` as well.
    state_in = testing.State.from_context(ctx, leader=True, relations={peer})
    state_out = ctx.run(ctx.on.relation_changed(peer, remote_unit=1), state_in)
    rel_out = state_out.get_relation(peer.id)
    # Check what the charm wrote, for example in rel_out.local_app_data.
```

See more: [](ops.testing.State.from_context)

```{note}
If your `charmcraft.yaml` uses a charmcraft extension (e.g.
`extensions: [flask-framework]`), the metadata, config, and actions that
the extension adds are automatically merged in when the testing framework
loads the charm spec. You do not need to manually specify them.

If your `charmcraft.yaml` defines keys that overlap with what the extension
provides (e.g. a config option with the same name), the testing framework
will raise a `ValueError`, matching the behaviour of `charmcraft pack`.
Rename or remove the overlapping keys to fix this.
```

## Generate tests from a deployed model

If your test needs realistic relation inputs from a deployed model, you can use `jhack scenario snapshot` to capture state, then adapt the generated data to `ops.testing` code.

For a workflow focused on relation debugging, see
[](#generate-tests-from-a-deployed-model).

## Mock beyond the State

If you wish to use the framework to test an existing charm type, you will probably need to mock out certain calls that are not covered by the `State` data structure. In that case, you will have to manually mock, patch or otherwise simulate those calls.

For example, suppose that the charm we're testing uses the [lightkube client](https://github.com/gtsystem/lightkube) to talk to Kubernetes. To mock that object, modify the test file to contain:

```python
from unittest.mock import MagicMock, patch

import pytest
from ops import testing

from charm import MyCharm


@pytest.fixture
def my_charm():
    with patch('charm.lightkube.Client'):
        yield MyCharm
```

Then you should rewrite the test to pass the patched charm type to the `Context`, instead of the unpatched one. In code:

```python
def test_charm_runs(my_charm):
    # Arrange:
    #  Create a Context to specify what code we will be running
    ctx = testing.Context(my_charm)
    # ...
```

```{note}

If you use pytest, you should put the `my_charm` fixture in a top level `conftest.py`, as it will likely be shared between all your unit tests.
```

## Reuse state

Each test is typically an isolated test of how your charm responds to a single event. However, sometimes it's more convenient to simulate several events in the same test. For example, to check what happens when your charm receives events in a particular order.

After checking a `State` object that `ctx.run` returns, you can provide the same state as input to another simulated event. If you need to modify the state between the events, create a new `State` object instead of modifying the original `State` object. For example:

```python
state_out = ctx.run(...)  # The State we want to reuse.
relation = state_out.get_relation(...)  # A relation we want to modify.

# Copy and modify the relation data.
new_local_app_data = relation.local_app_data.copy()
new_local_app_data['foo'] = 'bar'

# Create a new State.
new_relation = dataclasses.replace(relation, local_app_data=new_local_app_data)
new_state = dataclasses.replace(state_out, relations={new_relation})
```

## Access the charm instance

If you need to access the charm instance in a test, use the `testing.Context` instance as a context manager, then access `mgr.charm`. When setting up the context manager, use an event the charm doesn't observe, such as `update_status`. For example:

```python
# Charm code


class Charm(CharmBase):
    def workload_is_ready(self):
        ...  # Some business logic.
        return True


# Testing code


def test_charm_reports_workload_ready():
    ctx = testing.Context(Charm)
    state_in = testing.State(...)  # Some state to represent a ready workload.
    with ctx(ctx.on.update_status(), state_in) as mgr:
        assert mgr.charm.workload_is_ready()
        ...
```

## Treat warnings as errors

Configure pytest to treat warnings as errors, so that your tests fail when code raises a warning. Warnings tell you about problems before they bite in production: a deprecation warning means an API your charm relies on is going away, and a resource warning often points to a real cleanup bug. With the default settings, these only appear in the test output, where they're easy to miss. In `pyproject.toml`:

```toml
[tool.pytest.ini_options]
filterwarnings = [
    "error",
]
```

This catches warnings raised in the test process: from your charm code, from Ops, and from your dependencies. Ops uses `DeprecationWarning` when an API is scheduled for removal, and `ResourceWarning` for cleanup bugs (for example, leaked Pebble connections), so failing on those gives you early notice. The same `filterwarnings` setting is used for unit and integration tests (and any others you might have), since pytest (or anything else driving the tests in-process, like Jubilant) can also surface warnings. Note that, when Juju is executing the charm in an integration test, warnings raised (from your charm code, Ops, and your non-test dependencies) will go to the Juju log, and not be test errors.

If a dependency raises a warning that you can't do anything about, add an ignore filter for that specific warning, keeping `"error"` for everything else. For example:

```toml
[tool.pytest.ini_options]
filterwarnings = [
    "error",
    "ignore:websockets.legacy is deprecated:DeprecationWarning",
]
```

## Run your tests

If you created your charm with `charmcraft init`, your `tox.ini` file already has a `unit` environment. Run all your unit tests with:

```text
tox -e unit
```

Otherwise, run pytest with `src` and `lib` on the import path:

```text
PYTHONPATH=src:lib pytest tests/unit
```

## Examples

Machine charms:

- Our [machine-tinyproxy](https://github.com/canonical/operator/tree/main/examples/machine-tinyproxy/tests/unit) example charm, from [](machine-charm-tutorial)
- [ubuntu-manpages-operator](https://github.com/canonical/ubuntu-manpages-operator/tree/main/tests/unit)

Kubernetes charms:

- Our [k8s-3-postgresql](https://github.com/canonical/operator/tree/main/examples/k8s-3-postgresql/tests/unit) example charm, from the [](#integrate-your-charm-with-postgresql) chapter in our Kubernetes charm tutorial (the charms from other chapters also have unit tests)
- Our [httpbin-demo](https://github.com/canonical/operator/tree/main/examples/httpbin-demo/tests/unit) example charm

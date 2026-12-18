(how-to-guides)=
# How-to guides

These guides walk you through writing charms using Ops.

## Managing charms

As you write your charm, you'll use tools and resources from around the charming ecosystem.

```{toctree}
:maxdepth: 1

Manage charms <manage-charms>
```

To make your charm deployable from Charmhub, publish your charm.

- {doc}`Publish your charm on Charmhub <publish-your-charm-on-charmhub>`

Integrate your charm with applications that production charms most often support.

- {doc}`Set up production integrations <set-up-production-integrations>`

Once your charm is ready for wide production use, your next goal should be to get it publicly listed on Charmhub, so that it is visible in searches.

- {doc}`Make your charm discoverable <make-your-charm-discoverable>`

## Writing charm code and tests

Your charm is a Python project, with Juju-specific metadata in a file called `charmcraft.yaml`. After creating a repository for your charm, use {external+charmcraft:doc}`Charmcraft <index>` to generate the recommended project structure.

```{toctree}
:maxdepth: 1

Initialise your project <initialise-your-project>
```

Your charm depends on Ops, with standard structures for handling events, status, and errors. As you write your charm, make sure to follow best practices.

```{toctree}
:maxdepth: 1

Write and structure charm code <write-and-structure-charm-code>
```

Unit tests check that your charm correctly handles simulated events from Juju.

```{toctree}
:maxdepth: 1

Write unit tests for a charm <write-unit-tests-for-a-charm>
```

Integration tests check that your charm works correctly when deployed to a real Juju model.

```{toctree}
:maxdepth: 1

Write integration tests for a charm <write-integration-tests-for-a-charm>
```

You should automate your charm's tests using a continuous integration (CI) system.

```{toctree}
:maxdepth: 1

Set up continuous integration for a charm <set-up-continuous-integration-for-a-charm>
```

Juju provides a variety of debugging tools, which Ops integrates with.

```{toctree}
:maxdepth: 1

Log from your charm <log-from-your-charm>
Debug your charm <debug-your-charm>
Debug a Kubernetes charm <debug-a-kubernetes-charm>
How to handle Kubernetes pod termination <handle-kubernetes-termination>
```

## Managing machine workloads

Your charm is responsible for interacting with a workload.

```{toctree}
:maxdepth: 1

Run workloads with a machine charm <run-workloads-with-a-charm-machines>
```

## Managing containers

```{toctree}
:hidden:

Manage containers <manage-containers/index>
```

In a Kubernetes charm, your charm manages the workload by defining the {external+pebble:doc}`Pebble <index>` service configuration. Your charm can also use Pebble to run commands and read and write files in the workload container.

- {doc}`Manage the workload container <manage-containers/manage-the-workload-container>`
- {doc}`Manage files in the workload container <manage-containers/manage-files-in-the-workload-container>`

Pebble can regularly check that the workload is healthy and report back to your charm.

- {doc}`Manage Pebble health checks <manage-containers/manage-pebble-health-checks>`

Custom notices enable the workload to tell your charm that something has happened.

- {doc}`Manage Pebble custom notices <manage-containers/manage-pebble-custom-notices>`

Your charm can configure Pebble so that you can access metrics for services and health checks.

- {doc}`Manage Pebble metrics <manage-containers/manage-pebble-metrics>`

(how-to-guides-managing-features)=
## Managing features

Ops features broadly map to Juju features.

```{toctree}
:maxdepth: 1

Manage storage <manage-storage>
Manage resources <manage-resources>
Manage actions <manage-actions>
Manage configuration <manage-configuration>
Manage relations <manage-relations>
Manage leadership changes <manage-leadership-changes>
Manage libraries <manage-libraries>
Manage interfaces <manage-interfaces>
Manage secrets <manage-secrets>
Manage stored state <manage-stored-state>
Manage opened ports <manage-opened-ports>
Manage proxy configuration <manage-proxy-configuration>
Manage the charm version <manage-the-charm-version>
Manage the workload version <manage-the-workload-version>
```

## Tracing

Ops enables you to trace your charm code and send data to sources such as the [Canonical Observability Stack](https://documentation.ubuntu.com/observability/).

```{toctree}
:maxdepth: 1

Trace your charm <trace-your-charm>
```

## Security

To harden your charm and produce security documentation for users, work through [Security](#security), then follow these concrete actions.

```{toctree}
:maxdepth: 1

Secure your charm <secure-your-charm>
```

% TOC only. Nothing shown on the page.

```{toctree}
:hidden:

Publish your charm on Charmhub <publish-your-charm-on-charmhub>
Set up production integrations <set-up-production-integrations>
Make your charm discoverable <make-your-charm-discoverable>
```

## Migration guides

```{toctree}
:hidden:

Migration guides <migrate/index>
```

Harness is a deprecated framework for writing unit tests. You should migrate to state-transition tests.

- {doc}`Migrate unit tests from Harness <migrate/migrate-unit-tests-from-harness>`

pytest-operator and python-libjuju are deprecated. You should migrate integration tests to Jubilant and `pytest-jubilant`.

- {doc}`Migrate integration tests from pytest-operator <migrate/migrate-integration-tests-from-pytest-operator>`

Hooks-based charms use script files instead of Python code with Ops. You should migrate to Ops.

- {doc}`Migrate from a hooks-based charm <migrate/migrate-from-a-hooks-based-charm>`

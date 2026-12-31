# Ops documentation

```{toctree}
:maxdepth: 2
:hidden: true

tutorial/index
howto/index
reference/index
explanation/index
```

Ops is a Python framework for writing and testing [Juju](https://canonical.com/juju) charms.

The core `ops` package provides an API to respond to Juju events and manage your charm's application. Ops also includes extra packages for testing and tracing charms.

Ops promotes consistent and maintainable charm code. Its APIs help you separate different aspects of your charm, such as managing the application's state and integrating with other charms.

## Get started

````{grid} 1 1 2 2
```{grid-item-card} Generate charm code for a web app
Use our CLI tools to turn your 12-factor app into a charm that's ready to deploy. We support Django, FastAPI, Go, and more!

<a class="show-external" href="https://documentation.ubuntu.com/charmcraft/latest/tutorial/" title="(in Charmcraft latest)" target="_blank">Write your first 12-factor app charm</a>
```
```{grid-item-card} Write your first charm from scratch
For a hands-on introduction to charm development with Ops, try our tutorials:

- [Write your first machine charm](tutorial/write-your-first-machine-charm)
- [Write your first Kubernetes charm](tutorial/from-zero-to-hero-write-your-first-kubernetes-charm/index)
```
````

## In this documentation

### Foundations

````{domain} Foundations
```{slice} Charm code
{doc}`Get started <howto/initialise-your-project>`
{doc}`Write code <howto/write-and-structure-charm-code>`
{doc}`Use the logger <howto/log-from-your-charm>`
{doc}`ops reference <reference/ops>`
```

```{slice} Development process
{doc}`Overview <howto/manage-charms>` slice
{doc}`Event handling <explanation/holistic-vs-delta-charms>`
{doc}`Debug a charm <howto/debug-your-charm>`
```

```{slice} Machine charms
{doc}`Tutorial <tutorial/write-your-first-machine-charm>` slice
{doc}`Subordinate charms <explanation/subordinate-charms>`
{doc}`Run workloads <howto/run-workloads-with-a-charm-machines>`
```

```{slice} Kubernetes charms
{doc}`Tutorial <tutorial/from-zero-to-hero-write-your-first-kubernetes-charm/index>` slice
{doc}`Manage workload containers <howto/manage-containers/manage-the-workload-container>`
{doc}`Manage files <howto/manage-containers/manage-files-in-the-workload-container>`
{doc}`Debug a K8s charm <howto/debug-a-kubernetes-charm>`
```

```{slice} Pebble features
{doc}`Health checks <howto/manage-containers/manage-pebble-health-checks>`
{doc}`Custom notices <howto/manage-containers/manage-pebble-custom-notices>`
{doc}`Metrics <howto/manage-containers/manage-pebble-metrics>`
{doc}`ops.pebble reference <reference/pebble>`
```

```{slice} Charm libraries
{doc}`Manage libraries <howto/manage-libraries>`
```
````

### Juju features

````{domain} Juju features
```{slice} Config & actions
{doc}`Configuration <howto/manage-configuration>`
{doc}`Secrets <howto/manage-secrets>`
{doc}`Actions <howto/manage-actions>`
```

```{slice} Integration
{doc}`Relations <howto/manage-relations>`
{doc}`Overview of interfaces <explanation/charm-relation-interfaces>`
{doc}`Manage interfaces <howto/manage-interfaces>`
```

```{slice} Features
{doc}`Storage <howto/manage-storage>`
{doc}`Resources <howto/manage-resources>`
{doc}`Leadership <howto/manage-leadership-changes>`
```

```{slice} Networking
{doc}`Opened ports <howto/manage-opened-ports>`
{doc}`Proxy configuration <howto/manage-proxy-configuration>`
```

```{slice} Versions
{doc}`Charm version <howto/manage-the-charm-version>`
{doc}`Workload version <howto/manage-the-workload-version>`
```

```{slice} Stored state
{doc}`Overview <explanation/storedstate-guidance>` slice
{doc}`Use stored state <howto/manage-stored-state>`
```
````

### Quality and publishing

````{domain} Quality and publishing
```{slice} Tracing
{doc}`Overview <explanation/tracing>` slice
{doc}`Trace a charm <howto/trace-your-charm>`
{doc}`ops.tracing reference <reference/ops-tracing>`
```

```{slice} Testing
{doc}`Overview <explanation/testing>` slice
{doc}`Write unit tests <howto/write-unit-tests-for-a-charm>`
{doc}`Why state-transition tests? <explanation/state-transition-testing>`
{doc}`ops.testing reference <reference/ops-testing>`
{doc}`Write integration tests <howto/write-integration-tests-for-a-charm>`
```

```{slice} CI
{doc}`Set up continuous integration <howto/set-up-continuous-integration-for-a-charm>`
```

```{slice} Production readiness
{doc}`Charm maturity <explanation/charm-maturity>`
{doc}`Set up production integrations <howto/set-up-production-integrations>`
```

```{slice} Publishing
{doc}`Publish on Charmhub <howto/publish-your-charm-on-charmhub>`
{doc}`Make a charm discoverable <howto/make-your-charm-discoverable>`
```
````

### Security and support

````{domain} Security and support
```{slice} Security
{doc}`Overview <explanation/security>` slice
{doc}`Secure a charm <howto/secure-your-charm>`
```

```{slice} Long-term support
{doc}`Tool versions <explanation/versions>`
```

```{slice} Migrating legacy code
{doc}`Harness <howto/migrate/migrate-unit-tests-from-harness>`
{doc}`pytest-operator <howto/migrate/migrate-integration-tests-from-pytest-operator>`
{doc}`Hooks-based charm <howto/migrate/migrate-from-a-hooks-based-charm>`
```
````

## How this documentation is organised

This documentation uses the [Diátaxis documentation structure](https://diataxis.fr/).

- {doc}`Tutorials <tutorial/index>`
- {doc}`How-to guides <howto/index>`
- {doc}`Reference <reference/index>`, including {doc}`ops <reference/ops>`, {doc}`ops.testing <reference/ops-testing>`, and {doc}`ops.tracing <reference/ops-tracing>`
- {doc}`Explanation <explanation/index>`

## Related documentation

```{list-table}
:class: top-aligned

* - **{external+charmcraft:doc}`Charmcraft <index>`**
  - The CLI tool for initialising charms, packing charms, and interacting with [Charmhub](https://charmhub.io/). You'll find the {external+charmcraft:ref}`charmcraft.yaml specification <charmcraft-yaml-file>` especially helpful.
* - **{external+charmlibs:doc}`Charmlibs <index>`**
  - A listing of charm libraries and guidance on how to distribute your own libraries.
* - **{external+concierge:doc}`Concierge <index>`**
  - A CLI tool for setting up charm development environments.
* - **{external+jubilant:doc}`Jubilant <index>`**
  - A Python library that wraps the Juju CLI. Use Jubilant together with [`pytest-jubilant`](https://github.com/canonical/pytest-jubilant) for your integration tests.
* - **{external+juju:doc}`Juju <index>`**
  - The orchestration engine and CLI tool. You'll find the {external+juju:ref}`hooks reference <hook>` especially helpful. Juju's hooks correspond to events that your charm can observe.
* - **{external+pebble:doc}`Pebble <index>`**
  - The service manager inside containers (Kubernetes charms only). You'll find the {external+pebble:ref}`layer specification <layer-specification>` especially helpful.
```

## Demo charms

The Ops repository has several [demo charms](https://github.com/canonical/operator/tree/main/examples) that you can experiment with.

## Ops releases

[Read the release notes](https://github.com/canonical/operator/releases)

Ops releases are tracked in GitHub. To get notified when there's a new release, watch the [Ops repository](https://github.com/canonical/operator).

The `ops` package is [published on PyPI](https://pypi.org/project/ops/).

## Project and community

Ops is a member of the Ubuntu family. It's an open source project that warmly welcomes community contributions, suggestions, fixes and constructive feedback.

- [Report a bug](https://github.com/canonical/operator/issues)
- [Contribute](https://github.com/canonical/operator/blob/main/CONTRIBUTING.md)
- [Code of conduct](https://ubuntu.com/community/ethos/code-of-conduct)

For support, join [Charm Development](https://matrix.to/#/#charmhub-charmdev:ubuntu.com) on Matrix. You'll be able to chat with the maintainers of Ops (the Canonical Charm Tech team) and a friendly community of charm developers!

To follow along with updates and tips about charm development, join our [Discourse forum](https://discourse.charmhub.io/).

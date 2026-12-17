# 3.11.0 - 18 December 2026

## Breaking Changes

* Feat: Overlay the Juju-managed keys when the charm reads a unit databag ([#2637](https://github.com/canonical/operator/pull/2637))
* Fix: Leave departed units out of `relation.units` in `ops.testing` by @rahulsjha ([#2961](https://github.com/canonical/operator/pull/2961))

## Features

* Run a charm's events in a persistent worker process for `ops.testing` ([#2902](https://github.com/canonical/operator/pull/2902))

## Fixes

* Treat empty Pebble filters as no filter in `ops.testing` ([#2930](https://github.com/canonical/operator/pull/2930))
* Compare the whole JujuVersion in feature gates and equality ([#2989](https://github.com/canonical/operator/pull/2989))
* Reject invalid input between groups and huge values in parse_duration ([#2990](https://github.com/canonical/operator/pull/2990))
* Don't create a file named :memory: for SQLiteStorage(`Path(':memory:')`) ([#2992](https://github.com/canonical/operator/pull/2992))
* Validate action result keys a part at a time, and reject reserved parts in `ops.testing` ([#2939](https://github.com/canonical/operator/pull/2939))
* Treat an empty secret config value as unset in load_config ([#2933](https://github.com/canonical/operator/pull/2933))
* `ops.testing` notice IDs, secret revisions, relative mounts, departing unit 0, and custom event lookup ([#2856](https://github.com/canonical/operator/pull/2856))
* Copy action results in `ops.testing` by @Mohith1612 ([#2921](https://github.com/canonical/operator/pull/2921))
* Keep the Pebble layer fields that ops doesn't model by @rahulsjha ([#2960](https://github.com/canonical/operator/pull/2960))
* Make the consistency checker's type rules match Juju by @rahulsjha ([#2962](https://github.com/canonical/operator/pull/2962))
* Keep `pull()` memory use flat and its time linear by @abedalawieh ([#3055](https://github.com/canonical/operator/pull/3055))
* Don't hang in `ExecProcess.wait()` when a writer raises or stdin isn't read by @cristiangirlea ([#3053](https://github.com/canonical/operator/pull/3053))
* Raise `ops.testing` `exec()` writer errors from `wait()` by @Mohith1612 ([#3071](https://github.com/canonical/operator/pull/3071))
* Log a deferred event that is dropped because its type is unknown ([#2983](https://github.com/canonical/operator/pull/2983))
* Compare a Handle with other types without raising ([#2982](https://github.com/canonical/operator/pull/2982))
* Clean up unreferenced events whose kind contains digits ([#2984](https://github.com/canonical/operator/pull/2984))
* Unwrap stored values added to a StoredList ([#2979](https://github.com/canonical/operator/pull/2979))
* Skip symlinks to directories in pull_path by @abedalawieh ([#3056](https://github.com/canonical/operator/pull/3056))
* A collection of ops-tracing buffering and encoding fixes ([#2848](https://github.com/canonical/operator/pull/2848))
* Save serialization-alias fields and skip init=False fields when loading ([#2935](https://github.com/canonical/operator/pull/2935))
* Don't recurse in PrefixedEvents and BoundStoredState `__getattr__` ([#2985](https://github.com/canonical/operator/pull/2985))
* Handle a tracing provider without otlp_http on non-leader units by @Indian-boult ([#2918](https://github.com/canonical/operator/pull/2918))
* Don't recurse when reporting a juju-log failure as a security event ([#2988](https://github.com/canonical/operator/pull/2988))
* Raise in `observe()` when the emitter's path can't be read back ([#2981](https://github.com/canonical/operator/pull/2981))
* Warn when an observer's name doesn't find its method ([#2980](https://github.com/canonical/operator/pull/2980))
* Remove the controller storage auto-detection ([#2987](https://github.com/canonical/operator/pull/2987))
* Raise `RelationNotFoundError` from `Secret.grant()` and `revoke()` when the relation is gone by @aabolfadl ([#3045](https://github.com/canonical/operator/pull/3045))
* Don't stop services when a `Container.restart` name isn't in the plan by @shAsh-cy ([#3023](https://github.com/canonical/operator/pull/3023))
* Treat null values in a Pebble layer as unset ([#2874](https://github.com/canonical/operator/pull/2874))
* Send bytes from `ops.testing` `exec()` when encoding is None by @abedalawieh ([#3080](https://github.com/canonical/operator/pull/3080))
* Raise stdin read errors from `exec()` `wait()` instead of hanging by @cristiangirlea ([#3078](https://github.com/canonical/operator/pull/3078))
* Make `ops.testing`'s `Secret.grant()` and `revoke()` fail the way Juju does by @aabolfadl ([#3077](https://github.com/canonical/operator/pull/3077))

## Documentation

* Say what replan treats as a change, and what start does to a running service by @sabira-khan ([#3013](https://github.com/canonical/operator/pull/3013))
* Say which units can read and change an owned secret by @abedalawieh ([#3049](https://github.com/canonical/operator/pull/3049))
* Explain when a deferred handler runs again by @abedalawieh ([#3048](https://github.com/canonical/operator/pull/3048))
* Say which units an action runs on and when to check leadership by @abedalawieh ([#3050](https://github.com/canonical/operator/pull/3050))
* Expand topic index on homepage ([#3090](https://github.com/canonical/operator/pull/3090))
* Change charmcraft link in "How to manage storage" ([#3093](https://github.com/canonical/operator/pull/3093))

## Tests

* Check that a non-leader unit sends trace data ([#2922](https://github.com/canonical/operator/pull/2922))
* Give test_get_services_empty_names's layer an override ([#3041](https://github.com/canonical/operator/pull/3041))
* Compare `ops.testing`'s Pebble with real Pebble, call by call by @aabolfadl ([#3046](https://github.com/canonical/operator/pull/3046))

## CI

* Say to approve the release PR's workflows, and who will be thanked ([#3040](https://github.com/canonical/operator/pull/3040))
* Run selected example charm integration tests on PRs ([#2655](https://github.com/canonical/operator/pull/2655))
* Use jubilant-prewire when running Kubernetes example charm integration tests ([#3079](https://github.com/canonical/operator/pull/3079))
* Date release entries in New Zealand, and keep the first draft ([#3066](https://github.com/canonical/operator/pull/3066))
* Start Hyrum, the integration tests and the charmcraft profile tests from propose-release ([#3051](https://github.com/canonical/operator/pull/3051))
* Install tox-uv for the Hyrum check, so that uv charms run ([#3096](https://github.com/canonical/operator/pull/3096))

# 3.10.1 - 04 December 2026

## Fixes

* Escape backslashes in the filename when pushing a file ([#2901](https://github.com/canonical/operator/pull/2901))
* A collection of small model fixes ([#2852](https://github.com/canonical/operator/pull/2852))
* Match aliased config and action fields, and accept null metadata sections ([#2849](https://github.com/canonical/operator/pull/2849))
* Respect `additionalProperties` in the `ops.testing` consistency checker by @Indian-boult ([#2916](https://github.com/canonical/operator/pull/2916))
* Treat a check threshold of 0 as unset in `ops.testing`, as Pebble does by @rahulsjha ([#2959](https://github.com/canonical/operator/pull/2959))
* Use one Juju version rule for secrets in `ops.testing`, and match ops below Juju 3 ([#2942](https://github.com/canonical/operator/pull/2942))
* Raise `ModelError` for a declared resource missing from State ([#2912](https://github.com/canonical/operator/pull/2912))
* Combine Pebble layers in `ops.testing` the way Pebble does by @aabolfadl ([#2996](https://github.com/canonical/operator/pull/2996))
* Reject trailing input in `parse_rfc3339` ([#2991](https://github.com/canonical/operator/pull/2991))
* Don't drop deferred custom events in `ops.testing` ([#2811](https://github.com/canonical/operator/pull/2811))
* Fill in action parameter defaults in `ops.testing` by @Indian-boult ([#2919](https://github.com/canonical/operator/pull/2919))
* Allow `network-get` for container-scoped endpoints in `ops.testing` ([#2940](https://github.com/canonical/operator/pull/2940))

## Documentation

* Fix unit tests of Kubernetes tutorial charms, so that `override: merge` isn't expected ([#2951](https://github.com/canonical/operator/pull/2951))
* Point the interface docs at charmlibs ([#2710](https://github.com/canonical/operator/pull/2710))
* Remove the unavailable `rst2html` dependency ([#2994](https://github.com/canonical/operator/pull/2994))
* Recommend the holistic approach for most charms ([#2903](https://github.com/canonical/operator/pull/2903))
* Document the Harness freeze and ask PRs to cite Juju or Pebble behaviour ([#2928](https://github.com/canonical/operator/pull/2928))
* Add how-to guide for managing proxy configuration ([#2970](https://github.com/canonical/operator/pull/2970))

## Refactoring

* Move Pebble layer combining into `ops/_private/pebble_layers.py` by @aabolfadl ([#3020](https://github.com/canonical/operator/pull/3020))

## CI

* Check that the packages install together on PRs ([#2949](https://github.com/canonical/operator/pull/2949))
* Have Dependabot bump Hypothesis on the property-tests branch ([#2908](https://github.com/canonical/operator/pull/2908))
* Run the example charm unit tests with `ops` and `ops.testing` from the branch by @rahulsjha ([#2968](https://github.com/canonical/operator/pull/2968))
* Match failure issues by their Workflow footer, not the bare name ([#2910](https://github.com/canonical/operator/pull/2910))
* Exclude docs from dependabot uv updates ([#3016](https://github.com/canonical/operator/pull/3016))
* Update the release tools for a second draft, login credits and the public API ([#2998](https://github.com/canonical/operator/pull/2998))

# 3.10.0 - 20 November 2026

## Breaking Changes

* Fix: `ops.hookcmds` returns all the data that the hook commands output ([#2805](https://github.com/canonical/operator/pull/2805))

## Features

* Make the testing event class public as `ops.testing.Event` ([#2760](https://github.com/canonical/operator/pull/2760))
* Model juju-*-proxy model configs from Juju ([#2832](https://github.com/canonical/operator/pull/2832))
* Add a typed JSON encoding of `ops.testing.State` for worker processes ([#2828](https://github.com/canonical/operator/pull/2828))

## Fixes

* Avoid exponential backtracking in the `ops.testing` storage name check ([#2800](https://github.com/canonical/operator/pull/2800))
* `ops.testing.Container` fallback type checking; ty and pyrefly in ci by @Vivek1106-04 ([#2804](https://github.com/canonical/operator/pull/2804))
* Send the correct OTLP span kind from ops-tracing by @Vivek1106-04 ([#2824](https://github.com/canonical/operator/pull/2824))
* Preserve zero user and group IDs in Pebble services by @ItsM0rty ([#2847](https://github.com/canonical/operator/pull/2847))
* Accept tagged Juju versions and type lists in the `ops.testing` consistency checker ([#2857](https://github.com/canonical/operator/pull/2857))
* Preserve zero user and group IDs when merging Pebble exec checks by @nancy6547 ([#2867](https://github.com/canonical/operator/pull/2867))
* Handle an OSError connecting exec websockets like a websocket error ([#2877](https://github.com/canonical/operator/pull/2877))
* Close the socket when connecting an exec websocket fails ([#2876](https://github.com/canonical/operator/pull/2876))
* Wrap errors reading the Pebble response in `ConnectionError` ([#2875](https://github.com/canonical/operator/pull/2875))
* Encode bytes, mapping attributes and dropped counts per OTLP/JSON by @Vivek1106-04 ([#2827](https://github.com/canonical/operator/pull/2827))
* Skip symlinks in push_path, and keep going after a failed file ([#2851](https://github.com/canonical/operator/pull/2851))
* Use `CheckLevel.UNSET` for an unset level in `testing.CheckInfo` ([#2878](https://github.com/canonical/operator/pull/2878))
* Decode exec output incrementally, replacing undecodable bytes ([#2870](https://github.com/canonical/operator/pull/2870))
* Keep the check level when a merged layer does not set one ([#2872](https://github.com/canonical/operator/pull/2872))
* Keep non-ASCII characters and whitespace in pulled paths ([#2871](https://github.com/canonical/operator/pull/2871))
* Accept `ops.Port` in `testing.State`, compare ports by value, and report duplicate entities ([#2855](https://github.com/canonical/operator/pull/2855))
* Filter Pebble notices by type in `ops.testing` by @Indian-boult ([#2917](https://github.com/canonical/operator/pull/2917))

## Documentation

* Use the pydantic v2 validator in the typed config how-to ([#2802](https://github.com/canonical/operator/pull/2802))
* Upgrade K8s tutorial to api-demo-server 3.0.0 ([#2833](https://github.com/canonical/operator/pull/2833))
* Fix the Jubilant module name in the opened ports example ([#2844](https://github.com/canonical/operator/pull/2844))
* Make the Pebble check and stored state examples run ([#2777](https://github.com/canonical/operator/pull/2777))
* Remove the Scenario 6 to 7 upgrade guide ([#2836](https://github.com/canonical/operator/pull/2836))
* Add a how-to set up production integrations guide ([#2835](https://github.com/canonical/operator/pull/2835))
* Say that `pebble.CheckInfo.level` is `UNSET` when there is no level ([#2879](https://github.com/canonical/operator/pull/2879))
* Minor consistency fixes in Kubernetes tutorial ([#2893](https://github.com/canonical/operator/pull/2893))
* Update advice about `uv.lock`; update example charm dependencies and locking strategy ([#2889](https://github.com/canonical/operator/pull/2889))
* Set `filterwarnings` to `error` in example charms; other minor changes to match Charmcraft ([#2890](https://github.com/canonical/operator/pull/2890))
* Prevent file handle leaks in Kubernetes tutorial charms ([#2907](https://github.com/canonical/operator/pull/2907))
* Reconstruct tutorial charms and prevent linter errors ([#2904](https://github.com/canonical/operator/pull/2904))

## Tests

* Drop unused `MODEL_SETTINGS` from tox environments and example charms by @sundeep8967 ([#2702](https://github.com/canonical/operator/pull/2702))
* Declare ops-scenario and ops-tracing test dependencies ([#2891](https://github.com/canonical/operator/pull/2891))

## CI

* Update the charm-tech-code pins and use the new release tool options ([#2808](https://github.com/canonical/operator/pull/2808))
* Use the self-repository syntax for in-repo actions and workflows ([#2799](https://github.com/canonical/operator/pull/2799))
* Improve the release workflows after the 2.23.6 release ([#2812](https://github.com/canonical/operator/pull/2812))
* Fix open code scanning alerts ([#2840](https://github.com/canonical/operator/pull/2840))
* Run the property-tests branch's property tests nightly ([#2897](https://github.com/canonical/operator/pull/2897))

# 3.9.0 - 08 October 2026

## Features

* Add an exception note when `ModelError` is raised ([#2786](https://github.com/canonical/operator/pull/2786))

## Fixes

* Make `_CharmSpec` covariant in its charm type ([#2715](https://github.com/canonical/operator/pull/2715))
* Say which tracing destination rejected the data ([#2714](https://github.com/canonical/operator/pull/2714))
* Detect Pydantic dataclasses from before 2.11 when mapping aliases ([#2768](https://github.com/canonical/operator/pull/2768))
* Enforce relation databag read permissions on all access paths ([#2738](https://github.com/canonical/operator/pull/2738))
* Use cached leadership in security logging, renew lease on success by @cristiangirlea ([#2778](https://github.com/canonical/operator/pull/2778))
* A gone relation raises `RelationNotFoundError`, not "permission denied" ([#2748](https://github.com/canonical/operator/pull/2748))
* Treat an `_Abort(0)` from the charm's `__init__` as success in ops.testing ([#2780](https://github.com/canonical/operator/pull/2780))
* Record trace data in every ops.testing run with opentelemetry-sdk 1.45 ([#2787](https://github.com/canonical/operator/pull/2787))
* Let charms and libraries set `on` without a type: ignore ([#2775](https://github.com/canonical/operator/pull/2775))

## Documentation

* Surface the tool versions page ([#2712](https://github.com/canonical/operator/pull/2712))
* Update Concierge links and intersphinx URLs in doc source ([#2725](https://github.com/canonical/operator/pull/2725))
* Add retry loop to version check in K8s tutorial charm ([#2689](https://github.com/canonical/operator/pull/2689))
* Merge HACKING.md into CONTRIBUTING.md, fewer files in root ([#2734](https://github.com/canonical/operator/pull/2734))
* Add a how-to guide for securing a charm ([#2721](https://github.com/canonical/operator/pull/2721))
* Condense and trim CONTRIBUTING.md ([#2754](https://github.com/canonical/operator/pull/2754))
* Fix the self-review command in the discoverability how-to ([#2764](https://github.com/canonical/operator/pull/2764))
* Mount the project directory to a target relative to the home directory ([#2765](https://github.com/canonical/operator/pull/2765))
* Pull tutorial code snippets from examples/ ([#2544](https://github.com/canonical/operator/pull/2544))

## Tests

* Add conformance tests for the tracing and certificate_transfer interfaces ([#2711](https://github.com/canonical/operator/pull/2711))
* Make pyright check whole trees rather than a list of directories ([#2779](https://github.com/canonical/operator/pull/2779))

## Refactoring

* Drop typing.cast where narrowing can do the work ([#2723](https://github.com/canonical/operator/pull/2723))
* Only import pdb when a debugger is actually requested ([#2740](https://github.com/canonical/operator/pull/2740))

## CI

* Enrich scheduled-failure issues with an LLM triage pass ([#2663](https://github.com/canonical/operator/pull/2663), [#2781](https://github.com/canonical/operator/pull/2781))
* Stop tox writing a .venv redirect file in the examples ([#2769](https://github.com/canonical/operator/pull/2769))
* Move the release process from release.py to workflows ([#2772](https://github.com/canonical/operator/pull/2772))

# 3.8.3 - 30 September 2026

## **Security** Fixes

* Stop recording secret content, relation data, pod specs, and action results and log messages in trace data (GHSA-4356-5g33-3qrp)
* Stop including action results and action log messages in hook command errors

# 3.8.2 - 31 August 2026

## Fixes

* Compare full event paths when skipping duplicate notices (#2684)
* In `ops.testing`, don't pass a message when converting an unknown status by name (#2700)

## Documentation

* Give each best-practice admonition a stable anchor (#2524)
* Reword text that vale 3.17 flags as misspelled (#2695)
* Stop styling page references as blockquotes (#2666)
* Make the custom-endpoint-name sample test actually test something (#2664)
* Replace `requests` by `urllib` in K8s tutorial integration tests (#2687)
* Recommend spread directly, rather than charmcraft test (#2706)
* Extract sections in "how to write integration tests" to their own how-to guide (#2662)

## CI

* Point DB charm CI at the moved mysql-operators repo (#2551)
* Switch example charm integration tests to Concierge `k8s` preset (#2696)
* Use the upstream concierge presets again (#2699)

# 3.8.1 - 30 July 2026

## Fixes

* Align Juju naming rules with testing class rules (#2570)
* Do not attempt to mutate secret data in grant/revoke during tests (#2614)
* Allow `IdentityDict` to be assigned `IdentityAccess` (#2628)
* Only decode fields used by the data class in `Relation.load()` (#2636)
* Use `juju.wait` for workload version tests in Kubernetes tutorial (#2650)

## Documentation

* Wait longer for Loki data in Kubernetes tutorial integration tests (#2611)
* Add more guidance about charm naming (#2610)
* Fix tempo test_deploy URL (#2631)
* Add how-to guide for debugging Kubernetes charms (#2498)
* Revert to installed charmcraft for initing charms (#2635)
* Grab workload version in Kubernetes tutorial (#2559)
* Separate test_workload_version_is_set in Kubernetes tutorial chapter 3 (#2638)
* Add how-to guide to configure jubilant logs (#2619)
* Use autofunction for `layer_from_rockcraft` (#2648)
* Remove log_cli and log_file ini options; keep them as CLI arguments for integration tests (#2654)
* Fix typo in explanation of mock_version fixture usage (#2647)
* Switch Kubernetes tutorial charms to rock version of demo server (#2649)

## Tests

* Type-check testing/src/scenario and fix uncovered errors (#2615)

## CI

* Add dependency-review-action on PRs (#2587)
* Re-enable the tracing integration tests (#2586)
* Adopt new dependabot conventions (#2609)
* Drop unsupported cooldown.semver-major-days from github-actions block (#2617)
* Open an issue if a scheduled workflow fails (#2627)
* Hash-pin actions and drop zizmor config (#2612)
* Use uv-venv-lock-runner in tracing tox, align deps (#2651)

# 3.8.0 - 30 June 2026

## Features

* Note the socket path in Pebble tracing spans (#2555)

## Fixes

* Treat remote unit zero as explicit (#2454)
* Ensure resources are cleaned up in testing.Context (#2506)
* Close SQLite storage in Harness.cleanup() (#2507)
* Restore sys.breakpointhook on _Manager teardown (#2542)
* Avoid errors in finalisation due to already-closed websocket (#2548)
* Use the correct value for JUJU_HOOK_NAME when objects contain dashes (#2552)
* Avoid double-closing the framework in testing teardown (#2561)
* Don't leak exec I/O threads when waiting on the change fails (#2558)
* Take Pebble defaults into consideration when consistency checking Checks (#2567)
* Tear down `Runtime.exec()` when the charm raises (#2581)

## Documentation

* Fix small issues in K8s tutorial (#2540)
* Document user-secret observer lifecycle and secret-changed semantics (#2522)
* Replace CoC with link to Ubuntu Code of Conduct (#2564)
* Add a small note about -W error in the unit test how-to (#2560)
* Add doc about subordinate charms (#2455)
* Add 26.04 to the versions page and mark 2.23 as LTS (#2517)
* Clarify storage-detaching applies to both machine and K8s charms (#2554)
* Add guidance about names of workload-less charms (#2496)
* Fix first unit tests command in machine charm tutorial (#2574)
* Extend security explanation page to cover SEC0030 V1.3 gaps (#2571)
* Move docs to canonical.com/juju/docs/ops (#2545)
* Fix docstring of _Event._is_action_event (#2580)

## Tests

* Treat warnings as errors when running unit tests (#2541)
* Fix mock_temp_dir fixture's open() patch (#2553)
* Add integration tests for ops.hookcmds (#2520, #2562)
* Fix integration test flakes on Juju 3 k8s and Juju 4 secrets (#2584)

## Refactoring

* Avoid yaml.load() to silence security scanner false positives (#2523)
* Replace jsonpatch with an inline dict-diff (#2578)
* Move the otlp-json package to be a regular ops-tracing module (#2585)
* Distinguish between init and attribute types in testing state classes (#2331)

## CI

* Remove obsolete containerd workaround from integration workflow (#2519)
* Use the sys.monitoring coverage core (#2518)

# 3.7.1 - 28 May 2026

## Fixes

* Pass the endpoint name through to relation-get (#2499)

## Documentation

* Add a how-to guide focused on debugging charms (#2386)
* Add metadata descriptions to the debug and public listing how-to guides (#2415)
* Update tutorials and how-tos to use pytest-jubilant (#2406)
* Add how-to guide about CI (#2405)
* Test COS Lite integration with the k8s-5-observe charm (#2411)
* Update tutorials and example charms to match Charmcraft 4.2 (#2407)
* Update api_demo_server version to support non-amd64 architectures (#2448)
* Pin to 24.04 when launching VMs (#2457)
* Explain how to remove errored apps in k8s tutorial (#2445)
* Align example charms with pre-release Charmcraft (#2444)
* Add how-to guide for naming and initialising a charm (#2449)
* Add a how-to guide about publishing a charm (#2420)
* In the tutorials, recommend initing from GitHub (#2459)
* Fix integration tests of K8s tutorial charms (#2471)
* Replace the PGP key with the upstream page in SECURITY.md (#2474)
* Bump api_demo_server to 1.0.4 in docs and example charms (#2473)
* Refresh the machine workloads how-to (#2443)
* Add COS Lite integration tests to K8s tutorial (#2478)
* Add git workflow guidance for contributors (#2453)
* Update profile guidance in HACKING.md (#2486)
* Explain how to add an icon to a charm (#2451)
* Adopt latest Charmcraft profiles, incl juju_setup marker on integration tests (#2497)
* Improve support for agents, with Sphinx Stack upgrade (#2495)
* Improve how-to about managing files in containers (#2470)
* Improve Container.pull docs to avoid leaky files (#2508)
* Clarify Secret manage-permission error in testing.State (#2510)

## Tests

* Extend the type checking of the ops-scenario tests (#2234, #2235)
* Wait on ExecProcess after expected TypeError (#2509)

## CI

* Drop external action for checking PR title format (#2388)
* Add a dependabot cooldown (#2413)
* Sort the directory entries when updating the best practices list (#2422)
* Configure dependabot for the example charms (#2426)
* Pin zizmor and TIOBE tool versions in pyproject.toml rather than the workflow (#2437)
* Add 26.04 to smoke tests and remove outdated metadata.yaml (#2450)
* Use charmcraft test for example charm (#2440)
* Add workflow_dispatch trigger to workflows where it is useful (#2468)
* Ensure the correct job is selected in updating charm pins (#2500)

# 3.7.0 - 30 March 2026

## Features

* Enable interactive debugging via `breakpoint` in testing (#2363)
* ops.testing autoload support for charmcraft extensions (#2367)
* Allow testing.State.get_relation to accept relation objects (#2359)
* Support charmcraft.yaml format as meta for testing.Context (#2296)

## Fixes

* Correct type annotation for StorageMeta.properties (#2348)
* Move the testing.Container compatibility import so that mypy style checkers understand it (#2343)
* Hold only copies of user provided meta/config/actions in testing.Context (#2349)
* Deep-copy layer objects during testing.State plan rendering (#2380)
* Return copies from testing.State secret_get and action_get (#2379)
* Use timezone-aware datetimes in expiry calculation (#2378)
* Warn before clearing non-empty container in testing (#2365)

## Documentation

* Replace links to juju.is by canonical.com/juju (#2368)
* Refactor homepage to better put Ops in context (#2370)
* Add pytest-operator migration guide from Jubilant docs (#2381)
* Add a tip about AI help in the Jubilant migration guide (#2382)
* Mention jhack scenario snapshot (#2351)
* Update integration testing how-to guide (#2390)
* Explain K8s charms briefly at the start of the tutorial (#2392)
* Juju secrets identifier is now an opaque string (#2387)

## Tests

* Extend the type checking of the ops-scenario tests (#2230)

## CI

* Run ruff check --fix in tox -e format (#2369)
* Check example charms with mypy in CI (#2360)
* Update the list of published charms in the compatibility tests (#2384)
* Adjust minimum Python version in broad charm compatibility tests (#2317)

# 3.6.0 - 26 February 2026

## Features

* Bump default Juju version in `ops.testing.Context` to 3.6.14 (#2316)

## Fixes

* Correct the `Model.get_binding()` return type (#2329)
* Only show executable in `ExecError.__str__`, not full command line (#2336)
* Support Pydantic `MISSING` sentinel in `ops.Relation.save` (#2306)

## Documentation

* Add how-to subcategory for managing containers (#2309)
* Remove 2.19 version in docs, tweak ops.testing title (#2332)
* Use "true" and "false" consistently in the reference documentation (#2330)
* Add CLI args as another place to not put sensitive data (#2334)
* Fix remote unit kwarg in testing example (#2342)
* Clarify that secret labels are not names (#2337)

## Tests

* Set `SCENARIO_BARE_CHARM_ERRORS=true` in Ops tests that care (#2314)

## CI

* Fix releasing on branches with no `versions.md` doc (#2323)

# 3.5.2 - 11 February 2026

## Fixes

* Make testing.CheckInfo level arg type match pebble.CheckInfo.level (#2274)
* Make testing consistency check aware that `credential-get` is available on k8s in newer Juju (#2307)
* Drop unused `setuptools_scm` build dependency (#2310)

## Documentation

* Update Pebble version in Juju 3.6 (#2295)
* Refresh K8s tutorial to use Concierge and uv-based Charmcraft profile (#2285)
* Add missing "How to" in page titles (#2289)
* Fix and improve observability part of K8s tutorial (#2305)

# 3.5.1 - 28 January 2026

## Fixes

* Use `parse_rfc3339` for datetime parsing to support Juju 4 (#2264)
* Correct the value of `additional_properties` in the action meta in Juju 4 (#2250)
* Prevent `KeyError` on `auth-type` when creating `CloudCredential` object (#2268)
* `_checks_action` should return empty list when there are no changes (#2270)

## Documentation

* Provide examples in unit testing how-to, and other small improvements (#2251)
* Update the action how-to to explain the additionalProperties default flip (#2249)
* For state-transition tests, clarify about immutability and reusing state (#2153)
* Fix and clarify holistic example of handling storage (#2098)
* Remove comments from K8s tutorial and clarify about persisting data (#2253)
* Clarify handling of postgres relation data in K8s tutorial (#2256)
* Improve unit tests of httpbin demo charm (#2254)
* Add version information for tools in the charming ecosystem (#2231)
* Avoid emojis that render differently across platforms (#2273)
* Secrets over CMR comment added (#2271)
* Fix charm name in httpbin deploy command (#2276)
* Updated security@ubuntu.com PGP key (#2286)

## Tests

* Remove unnecessary test module (#2247)

## CI

* Replace git reference injection with wheel artifacts in charm test workflows (#2252)
* Explicitly provide the charmcraft repo location in CI (#2277)
* Remove outdated custom signature generation (#2280)

# 3.5.0 - 18 December 2025

## Features

* Env var to control exception wrapping in tests (#2142)
* Deprecate testing.Context.charm_spec (#2219)

## Documentation

* Fix charmcraft init command (#2210)
* Update CI examples to use uv and tox-uv (#2213)
* Update and clarify info about environment prep (#2217)
* Match Charmcraft profiles in tox.ini example for integration testing (#2221)
* Use base 24.04 for httpbin-demo charm (#2222)
* Clarify parts of the machine charm tutorial (#2223)
* Match Charmcraft profiles in "Write and structure charm code" (#2220)
* Use cosl binary in K8s tutorial charm to work around error (#2232)
* Fix URL issues by updating doc starter pack (#2238)

## Tests

* Don't skip tests if ops[testing] isn't installed (#2215)
* Switch the integration test charms to use the uv plugin (#2218)

## CI

* Avoid jitter in the best practice doc PRs (#2193)
* Ignore PERF401 (manual list comprehension) across the repo (#2201)
* The git commands need to be run in the operator directory as well (#2197)
* Have cycle in the sbomber manifests use the default value (#2209)
* Add pytest.warns to note an expected warning (#2092)
* Update release script to handle non-final versions (#2199)
* Add ops-tracing as a dependency for the observability tests (#2239)
* Add scheduled workflow for packing and integration testing example charms (#2233)

# 3.4.0 - 27 November 2025

## Breaking Changes

* Fix: Change JujuContext.machine_id from int to str (#2108)
* Fix: Ensure that the testing context manager is exited when an exception occurs (#2117)

## Features

* Add a low-level API for the Juju hook commands (#2019)
* Make PebbleClient file methods also accept pathlib.PurePath (#2097)
* Log the total number of deferred events (#2161)
* Allow setting the Juju availability zone and principal unit in the testing Context (#2187)

## Fixes

* Allow actions without params or descriptions in ops[testing] (#2090)
* Ensure `ops.Pebble.pull` cleans up temporary files if it errors (#2087)
* Make secret info description visible to the charm in ops[testing] (#2115)
* Raise ActionFailed when using Context as a context manager (#2121)
* Detect categories with an exclamation mark indicating breaking changes (#2132)
* Normalise Secret.owner to 'app' for ops[testing] output state (#2127)
* Don't cache secret metadata in Ops (#2143)
* Secret-info-get cannot be provided with both an ID and a label (#2170)
* Minor hookcmds fixes (#2175)

## Documentation

* Update referenced examples for managing interfaces (#2068)
* Tidy up spelling and formatting in several places (#2060)
* Add missing assignment to state_out in unit tests how-to (#2075)
* Update the holistic/delta explanation with the reconciler pattern (#2029)
* Fix broken setup/teardown links in README (#2094)
* Update info about release docs, mark testing changelog as not maintained (#2074)
* Switch to makefile for building the docs (#2073)
* Document how to extract the charm instance from the testing context (#2084)
* Add a how-to guide for migrating away from Harness (#2062)
* Rename hook tools to hook commands (#2114)
* Remove legacy how-to guide for Harness (#2122)
* Update the Juju release the metrics functionality is removed from 4.0 to 3.6.11 (#2126)
* Clarify that Context is the testing context not only the Juju context (#2123)
* Explain the Charmhub public listing process and add a reference list of best practices (#1989)
* Expand next steps for K8s tutorial (#2034)
* Remove mention of the `simple` Charmcraft profile (#2138)
* Expand landing pages with summaries of pages (#2140)
* Update environment setup for integration tests and K8s tutorial (#2124)
* Replace machine charm tutorial by an improved tutorial (#2119)
* Change HACKING.md instructions for maintaining Charmcraft profiles (#2151)
* In integration tests, use consistent approach to logging and packing (#2150)
* In integration testing how-to, clarify that Juju model is destroyed after all tests in the model complete (#2154)
* Remove Charmcraft channel specifier from machine charm tutorial (#2148)
* Add AI contribution note and style guideline for type annotation of return values (#2168)
* Add ops[testing] to the ops.testing docstring (#2171)
* Add links to the Juju hook from each event class (#2176)
* Add a short umask note (#2184)

## Tests

* Re-enable testing consistency checks after disabling them (#2141)
* Expand secrets integration and state transition tests (#2130)

## Refactoring

* Use ops.hookcmds in _ModelBackend (#2116)
* Don't get the storage details from --help (#2172)
* Drop 3.8 and 3.9 compatibility code (#2173)
* Use json.dumps to produce the YAML in relation-set and state-set (#2174)
* Rely on type annotations instead of casts in hookcmds (#2179)

## CI

* Add integration and state transition tests for the secrets API (#2078)
* Temporarily disable tracing integration tests (#2102)
* Add secrets tests follow-up (#2105)
* Support monorepos in ops charm compatibility testing (#2100)
* Test both Charmcraft 3 and Charmcraft 4 profiles (#2103)
* Add automated doc checks (and related starter pack updates) (#2099)
* Clean up accidental workflow trigger (#2144)
* Test if package versions match dependency versions before publishing (#2139)
* Update spelling (#2167)
* Test against 4.0/stable (#2186)
* Store charmcraft logs if smoke tests fail (#2192)
* Use Juju channel 4/stable in Ops smoke tests (#2190)

# 3.3.0 - 29 September 2025

## Features

* Expose the Juju hook context in ops.JujuContext (#1996)

## Fixes

* In testing, separate relation data cache from mock Juju backend (#2052)

## Documentation

* Use uv for testing and packing the httpbin charm (#2011)
* Improve intro to ops.testing reference (#2023)
* In httpbin charm integration tests, add env var for charm file to deploy (#2018)
* Update get_cloud_spec doc now that credential-get works on K8s (#2031)
* Note that arbitrary_types_allowed is required when ops.Secret is used in a Pydantic class (#2038)
* Clean up Resources.fetch docstring, add ModelError exception (#2039)
* Note that the peer databag isn't usable during the install event (#2051)
* Fix testing code in actions how-to guide (#2054)

## CI

* Nicer logging output in the release script using rich (#2017)
* Clean up PYTHONPATH in tox.ini (#2058)

# 3.2.0 - 28 August 2025

## Features

* Add security event logging (#1905)
* Surface JUJU_MACHINE_ID envvar in testing env (#1961)
* Add a new log target type opentelemetry (#1937)

## Documentation

* Update links and config for switch to documentation.ubuntu.com/ops (#1940)
* Update the required Python version and note the 2.x documentation site (#1946)
* Be consistent with recommending self.config (#1947)
* Use latest styles from starter pack and remove .html extensions (#1951)
* Remove .html extensions from hardcoded links (#1955)
* Fix broken URLs in sitemap (#1956)
* Add related doc links to homepage (#1959)
* Use classes from ops instead of ops.<submodule> (#1968)
* Fix unstyled error pages (#1969)
* Add Google Analyics integration and cookie consent banner (#1971)
* Refresh docs homepage with more context about Ops (#1964)
* Update link to Charmlibs docs (#1985)
* Remove unnecessary pages from sitemap (#1979)
* Update the httpbin example charm to Jubilant (#1987)
* Update the Zero to Hero tutorial to Jubilant (#1988)
* Add model-config best practice note (#1990)
* Change some best practices to tips (#2001)
* Add integration test for invalid config in httpbin charm (#2002)
* Make a `Layer` instead of a `LayerDict` in the httpbin charm (#2003)
* Update how-to to feature Jubilant (#2000, #2004)
* Use Charmcraft-style format and lint for example charms, not Ops-style (#2008)
* Update broken link to HookVars source code (#2006)

## CI

* Fixes for the SBOM and security scan workflow, and trigger it on publishing (#1916)
* Store the charmcraft logs if packing fails (#1936)
* Install release dependencies for the TIOBE analysis (#1930)
* Add Juju 4/beta to the smoke test matrix (#1963)
* Adjust permissions block in publish workflow (#1984)
* Update actions/checkout to v5 (#1993)
* Enable doctests (#1991)
* Ignore juju/4 timeouts (#1998)
* Remove the token for SBOM and security scan workflow (#2009)
* Speed up integration test (#1978)

# 3.1.0 - 30 July 2025

## Features

* Release automation script (#1855)
* Add app_name and unit_id attributes to testing.context (#1920)
## Fixes

* If an event ends with _abort(0) tests should behave as if it ended successfully (#1887)
* If self.app is not actually set avoid a new crash location (#1897)
* Only add the remote unit for departed and broken relation events, fix ordering (#1918)
* Add the remote unit to relation.data but not relation.units (#1925)
## Documentation

* Use load_config in the httpbin example charm (#1852)
* Update HACKING.md with how to bump `ops` version in Charmcraft profiles (#1872)
* Change title of docs site (#1890)
* Use config and action classes in the Kubernetes tutorial (#1891)
* Reference example charms from K8s tutorial and fix consistency (#1898)
* Update style guide (#1720)
* Fix issues in how-to guide for stored state (#1901)
* Link out to the 12-factor tutorials from the tutorial index page (#1902)
* Replace broken link in testing explanation (#1913)
* Expand the storage how-to with content from Juju docs scheduled for removal (#1915)
* Ops tracing how to (#1853)
* Add a security explanation doc (#1904)


## Tests

* Replace Python version to 3.10 for observability charm tests (#1914)
## CI

* Use httpbin demo charm for the Charmcraft pack test (#1895)
* Move TIOBE workflow to self-hosted runners (#1912)
* Add SBOM generation and secscan workflow (#1906)
* Build and publish in one step (#1857)
* Update the name and email when updating the charm pins (#1924)
* Drop smoke test against 20.04 (#1923)

# 3.0.0 - 02 July 2025

The minimum version of Python for Ops 3.x is 3.10.

## Documentation

* Be consistent with recommending self.app and self.unit (#1856)

## CI

* Hotfix, publish job for ops-tracing (#1865)

# 2.23.0 - 30 June 2025

## Features

* Support for config schema as Python classes (#1741)
* Support for action parameter schema as Python classes (#1756)
* Ops[tracing] compatibility with jhack (#1806)
* Support for relation data schema as Python classes (#1701)
* Add CheckInfo.successes field and .has_run property (#1819)
* Provide a method to create a testing.State from a testing.Context (#1797)
* Expose trace data in testing (#1842)
* Add a helper to generate a Layer from rockcraft.yaml (#1831)

## Fixes

* Correctly load an empty Juju config options map (#1778)
* Fix type annotation of container check_infos in ops.testing (#1784)
* Restrict the version of a dependency, opentelemetry-sdk (#1794)
* Remote unit data is available in relation-departed (#1364)
* Juju allows access to the remote app databag in relation-broken, so Harness should too (#1787)
* Don't use private OpenTelemetry API (#1798)
* Do not return this unit in a mocked peer relation (#1828)
* Testing.PeerRelation properly defaults to no peers (#1832)
* In meter-status-changed JUJU_VERSION is not set (#1840)
* Only provide the units belonging to the app in Relation.units (#1837)

## Documentation

* Remove two best practices, and drop two to tips (#1758)
* Update link to Charmcraft for managing app config (#1763)
* Update link to Juju documentation for setting up deployment (#1781)
* Fix external OTLP link (#1786)
* Distribute the ops-scenario README content across the ops docs (#1773)
* Improve testing.errors.UncaughtCharmError message (#1795)
* In the "manage the charm version" how-to, give an example of using override-build (#1802)
* Small adjustments to the 'how to trace charm code' doc (#1792)
* Replace Harness example and fix links in README (#1820)
* Add httpbin charm from Charmcraft as an example charm (#1743)
* Fix on_collect mistake in sample code (#1829)
* Update code in K8s tutorial, with source in repo (part 2) (#1734)
* Update Loki section on charming zero-to-hero tutorial (#1847)
* Remove expandable boxes of text (#1844)
* Improve httpbin charm by removing defer() and adding collect_status (#1833)
* Move {posargs} to the end of pytest command lines in tox.ini (#1854)

## CI

* Install the ops[tracing] dependencies for the TIOBE action (#1761)
* Add ops-scenario and ops-tracing as explicit installs for TIOBE (#1764)
* Persist credentials for update-charm-pins workflow (#1766)
* Stop smoke testing Charmcraft 2 (#1782)
* Use Charmcraft 3.x for smoke testing 20.04 and 22.04 (#1821)
* Enable xdist for the 'unit' tox environments (#1830)

# 2.22.0 - 29 May 2025

## Features

* Add Juju topology labels (#1744)

## Fixes

* Turn on databag access validation in `__init__` (#1737)
* Allow event suffixes to appear in event names in `ops.testing` (#1754)

## Documentation

* Document how to manage metrics (#1692)
* Link to our docs from the top of our README (#1710)
* Update code in K8s tutorial, with source in repo (part 1) (#1719)
* Update links to juju.is/docs (#1725)
* Fix link in breakpoint output, remove link from Harness error message (#1726)
* Update Matrix channel name to Charm Tech (#1740)
* Rename configurations to configuration (#1746)
* Fix typos in code snippets by @MattiaSarti (#1750)

## CI

* Add `ops[tracing]` integration tests (#1686)
* Pin workflows by hash (#1721)
* Disable alertmanager compatibility tests until upstream fix (#1745)
* Remove explicit scopes and update HACKING.md (#1748)
* Pin trusted workflows by tag (#1752)
* Re-enable `alertmanager-k8s-operator` in observability charm tests (#1753)
* Fix reporting to TIOBE after `ops[tracing]` addition (#1755)

# 2.21.1 - 1 May 2025

## Reverted

* Reverting "run deferred events with fresh charm instances" (#1711)

## Documentation

* Add best practices about status (#1689)

# 2.21.0 - 30 Apr 2025

## Features

* Ops[tracing] (with a first-party charm lib) (#1612)
* Pebble identities (#1672)
* Run deferred events with fresh charm instances (#1631)

## Fixes

* Allow TLS 1.2 in ops-tracing (#1705)
* Try to fix flaky pebble exec test (#1664)

## Documentation

* Add best practice note around using tooling provided by the charmcraft profile (#1700)
* Clarify guidance about designing python modules (#1670)
* Fix a bug in the k8s tutorial doc about unit test (#1688)
* Fix broken link in readme (#1679)
* Fix links to juju docs (#1681)
* Fix tox command in hacking.md (#1661)
* Improve landing page of kubernetes charm tutorial (#1660)

## CI

* Add zizmor to static check github workflows (#1656)
* Change prerelease setting used to add latest ops and scenario (#1682)
* Don't pin release jobs to github environments (#1683)
* Don't run tests within the publish job (#1684)
* Fix smoke test (#1698)
* Post-release versioning, release process update + workflow fix (#1658)
* Rename "tox -e fmt" to "tox -e format" (#1668)

## Tests

* Fix overly specific test that fails sometimes with tracing (#1695)

# 2.20.0 - 31 Mar 2025

## Features

* Add a `remove_revision()` method to `SecretRemoveEvent` and `SecretExpiredEvent` (#1624)
* Add `Relation.remote_model` property (#1610)
* Efficient implementation of `RelationDataContent.update` (#1586)
* Expose the config metadata in `CharmMeta` (#1648)
* Add the ability to emit custom events in unit tests (#1589)
* Check that the check-infos in `testing.Container` match the plan (#1630)
* `ops.testing.State` components are less mutable (#1617)

## Fixes

* Assorted fixes for Pebble layer merging in Harness and Scenario (#1627)

## Documentation

* Add a docs link to the Harness deprecation warning (#1513)
* Add best practices and a "manage charms" how-to (#1615)
* Add section about services with long startup time (#1604)
* Clarify how to use mounts in `ops.testing.Container` (#1637)
* Fix code snippet indentation (#1649)
* Fix Scenario example (#1616)
* Move hooks-based charm migration guide (#1636)
* Putting test into each chapter of the tutorial (#1647)
* Refactor how-to unit test according to comments (#1642)
* Refactor test docs to 1 explanation and 2 how-tos (#1628)
* Remove the charm-tech@lists.launchpad.net email address (#1632)
* Remove tutorial chapters that are covered by the how-to guide (#1511)
* Stack args vertically for long signature lines (#1641)
* Testing explanation (#1635)
* Unify charm test docs how to (#1639)

## CI

* Exclude vault-k8s-operator until the system can handle monorepos (#1650)
* Use the latest version of ops-scenario in the compatibility tests (#1608)

# 2.19.0 - 27 Feb 2025

## Features

* Expose the Juju version via Model objects (#1563)
* Support starting and stopping Pebble checks, and the checks enabled field (#1560)

## Documentation

* Update logo and readme by @tmihoc (#1571)
* Fill out remaining external link placeholders (#1564)
* Use noun relation and verb integrate (#1574)
* Update ref to charmcraft.yaml reference by @medubelko (#1580)
* Add a how-to for setting open ports (#1579)
* Fix links that pointed to earlier Juju docs (#1575)
* Update links to Charmcraft docs (#1582)
* Small updates to machine charm tutorial (#1583)

## CI

* Update list of charms and handle increasing uv usage (#1588)
* Handle presence/absence of "static" and "static-charm" envs (#1590)

# 2.18.1 - 5 Feb 2025

## Fixes

* Ensure that the event snapshot is available when one observer defers and another does not (#1562)
* Maintain transaction integrity on first run (#1558)

## Documentation

* Set up intersphinx and add links (#1546)

# 2.18.0 - 30 Jan 2025

## Features

* Don't store duplicate events in the notice queue (#1372)

## Fixes
* Remove ops.main.main deprecation warning, and avoid warnings in action output (#1496)

## Documentation
* Use the right ops-scenario for building the docs (#1470)
* Go full Diátaxis, ingesting the relevant juju.is/docs/sdk documentation by @tmihoc (#1481)
* Update boilerplate links (#1515)
* Fix broken links and use cross references instead of absolute links (#1519)
* Use explicit framework param instead of *args (#1523)
* Add doc style tips to HACKING.md (#1528)
* Fix link to Juju docs in Kubernetes charm tutorial (#1529)
* Remove the publish badge from the README (#1505)
* Add how-to for storing state (#1534)
* Improve info about contributing to docs (#1533)
* Fix formatting errors in HACKING.md (#1539)

## Continuous Integration
* Add support for injecting the latest ops when uv is used (#1477)
* Don't cancel other unit tests when one fails (#1471)
* Use Concierge to set up the smoke test environments (#1541)
* Bump poetry to 2.0 to match downstream (#1542)
* Enable the prometheus-k8s revision updates again (#1544)
* Include Juju 2.9 in the smoke tests (#1545)

## Testing
* Handle warnings generated by our own tests (#1469)
* Allow check to fail an additional time when running the test (#1531)

# 2.17.1 - 28 Nov 2024

## Fixes

* Make `push_path` open in binary mode so it works on non-text files (#1458)

## Documentation

* Use `MaintenanceStatus` for local issues (#1397)
* Explicitly document that `collect-status` is is run on every hook (#1399)
* Use our docs URL for the `ogp:url` properties Sphinx generates (#1411)
* Set the `READTHEDOCS` context variable (#1410)
* Fix Read the Docs ad placement (#1414)
* Clarify where `StoredState` is stored, and the upgrade behaviour (#1416)
* Fix copy 'n' paste error in `stop_services` docstring (#1457)

## Continuous Integration

* Configure the labels for dependabot PRs (#1407)
* Disable the automatic ops[testing] releasing (#1415)
* Use the actual poetry command, rather than manually tweaking the file (#1443)
* Fix broken GitHub variable expansion (#1446)
* Coverage report generation should also include testing/src/scenario (#1453)
* Fix PR title CI job concurrency (#1451)
* Adjust the release process to handle publishing ops and ops[testing] (#1432)
* A better way than commenting out external repos (#1463)
* Use more descriptive names for the publish workflows (#1464)
* Move the XML coverage report to .report (#1465)

## Refactoring

* Import the ops[testing] repository (#1406)
* Update linting with the latest ruff (#1441)

# 2.17.0 - 26 Sep 2024

## Features

* Optionally install Scenario with `ops[testing]` and expose the names in ops.testing (#1381)
* Change ops.main() so that you don't need to `type: ignore` it (#1345)
* Expand the secret ID out to the full URI when only given the ID (#1358)
* Add a JujuVersion property for Pebble log forwarding to Loki (#1370)
* Preemptively raise `InvalidStatusError` instead of waiting for Juju:
    * Make it an error to call `CollectStatusEvent.add_status` with error or unknown (#1386)
    * Document and validate settable status values in `_ModelBackend.set_status` (#1354)

## Fixes

* Fix type of `StatusBase` subclasses by calling `StatusBase.register` in `__init_subclass__` (#1383)
* `Secret.set_info` and `Secret.set_content` can be called in the same hook (#1373)

## Documentation

* Add top-level intro and module-level intros (#1320)
* Update the links to the Pebble docs (#1362)
* Note about repeatedly setting secret value in Juju 3.6 (#1366)
* `config-changed` is triggered by Juju trust (#1357)
* Typo on `CharmBase` inheritance example by @theofpa (#1349)
* Docs: move Pebble to a separate page (#1392)

## Continuous Integration

* Periodically run the unit tests of all GitHub-hosted published charms (#1365)
* Update the TIOBE reporting for the changes in coverage calculation (#1367)
* Spell-check the code as part of linting (#1388)
* Run the smoke tests on a schedule (#1387)

## Testing

* Fix tests that leaked environment variables (#1385)

## Refactoring

* Move the content of `ops.testing` to `ops._private.harness` (#1369)
* Keep the `unittest.mock` names in the 'mock' namespace (#1379)
* Deprecate `StatusBase.register` decorator (#1384)

## Chores

* Note Juju version on legacy workaround (#1355)
* Re-enable test now that Pebble directory permissions are fixed (#1363)
* Generate warnings for events that will be removed in Juju 4.0 (#1374)

# 2.16.1 - 5 Sep 2024

## Fix

* Don't alter os.environ when creating a Harness (#1359)

# 2.16.0 - 29 Aug 2024

## Features

* Add the description field to SecretInfo in (#1338)

## Refactor

* Parse JUJU_* environment variables in one place in (#1313)

## Fixes

* Fix reading Juju secret expiry dates in (#1317)
* Correct the signature of .events() in (#1342)

## Documentation

* Security policy change to only support each active major release in (#1297)
* Add Juju version markers in (#1311)
* Use Sphinx 8 in (#1303)
* Live reload documentation with sphinx-autobuild in (#1323)

## Tests

* Update the smoke test series/bases in (#1318)
* Run pytest in parallel with pytest xdist in (#1319)
* Bump Pyright to 1.1.377 in (#1332)
* Run tests on Python 3.12 and the install test on Python 3.13 in (#1315)

## CI

* Add a workflow that runs the TIOBE quality checks in (#1301)
* Allow executing the TIOBE workflow manually in (#1321)
* Make Pyright report unnecessary type ignore comments in (#1333)
* Enable linting of docs/custom_conf.py in (#1330)

# 2.15.0 - 22 Jul 2024

## Features

* Add support for Pebble check-failed and check-recovered events (#1281)

## Fixes

* Pass secret data to Juju via files, rather than as command-line values (#1290) fixing CVE-2024-41129
* Include checks and log targets when merging layers in ops.testing (#1268)

## Documentation

* Clarify distinction between maintenance and waiting status (#1148)

## CI

* Bump the Go version to match Pebble (#1285)
* Run ruff format over charm pin update code (#1278)
* Bump certifi from 2024.2.2 to 2024.7.4 in /docs (#1282)
* Update charm pins (#1269)

# 2.14.1 - 27 Jun 2024

## Fixes

* Add connect timeout for exec websockets to avoid hanging (#1247)
* Adjust Harness secret behaviour to align with Juju (#1248)

## Tests

* Fix TypeError when running test.pebble_cli (#1245)
* Properly clean up after running setup_root_logging in test_log (#1259)
* Verify that defer() is not usable on stop,remove,secret-expired,secret-rotate (#1233)

## Documentation

* Fix HACKING.md link on PyPI, and internal links (#1261, #1236)
* Add a section to HACKING.md on PR titles (commit messages to main) (#1252)
* Add release step to update pinned charm tests (#1213)
* Add a security policy (#1266)

## CI

* Only run tests once on push to PR (#1242)
* Validate PR title against conventional commit rules in (#1262)
* Only update ops, not all dependencies, in charm tests in (#1275)
* Add artefact attestation (#1267)

# 2.14.0 - 29 May 2024

## Features

* Add a `__str__` to ActionFailed, for better unexpected failure output (#1209)

## Fixes

* The `other` argument to `RelatationDataContent.update(...)` should be optional (#1226)

## Documentation

* Use the actual emoji character rather than GitHub markup, to show properly on PyPI (#1221)
* Clarify that SecretNotFound may be raised for permission errors (#1231)

## Refactoring

* Refactor tests to pytest style (#1199, #1200, #1203, #1206)
* Use `ruff` formatter and reformat all code (#1224)
* Don't use f-strings in logging calls (#1227, 1234)

# 2.13.0 - 30 Apr 2024

## Features

* Added support for user secrets in Harness (#1176)

## Fixes

* Corrected the model config types (#1183)
* In Harness, only inspect the source file if it will be used - this fixed using Harness in a Python REPL (#1181)

## Documentation

* Updated publishing a release in HACKING.md (#1173)
* Added `tox -e docs-deps` to compile requirements.txt (#1172)
* Updated doc to note deprecated functionality in (#1178)

## Tests

* First stage of converting tests from unittest to pytest (#1191, #1192, #1196, #1193, #1195)
* Added `pebble.CheckInfo.change_id` field (#1197)

# 2.12.0 - 28 Mar 2024

## Features

* Added `Model.get_cloud_spec` which uses the `credential-get` hook command to get details of the cloud where the model is deployed (#1152)

## Fixes

* Update Pebble Notices `get_notices` parameter name to `users=all` (previously `select=all`) (#1146)
* Warn when an observer weakref is lost (#1142)
* More robust validation of observer signatures (#1147)
* Change `Model.relation.app` type from `Application|None` to `Application` (#1151)
* Fix attaching storage in Harness before `begin` (#1150)
* Fixed an issue where `pebble.Client.exec` might leak a `socket.timeout` (`builtins.TimeoutError`) exception (#1155)
* Add a consistency check and default network to `add_relation` (#1138)
* Don't special-case `get_relation` behaviour in `leader-elected` (#1156)
* Accept `type: secret` for config options (#1167)

## Refactoring

* Refactor main.py, creating a new `_Manager` class (#1085)

## Documentation

* Use "integrate with" rather than "relate to" (#1145)
* Updated code examples in the docstring of `ops.testing` from unittest to pytest style (#1157)
* Add peer relation details in `Harness.add_relation` docstring (#1168)
* Update Read the Docs Sphinx Furo theme to use Canonical's latest styling (#1163, #1164, #1165)

# 2.11.0 - 29 Feb 2024

## Features

* `StopEvent`, `RemoveEvent`, and all `LifecycleEvent`s are no longer deferrable, and will raise a `RuntimeError` if `defer()` is called on the event object (#1122)
* Add `ActionEvent.id`, exposing the JUJU_ACTION_UUID environment variable (#1124)
* Add support for creating `pebble.Plan` objects by passing in a `pebble.PlanDict`, the
  ability to compare two `Plan` objects with `==`, and the ability to create an empty Plan with `Plan()` (#1134)

## Fixes

* The remote app name (and its databag) is now consistently available in relation-broken events (#1130)

## Documentation

* Improve the `can_connect()` API documentation (#1123)

## Tooling

* Use ruff for linting (#1120, #1139, #1114)

# 2.10.0 - 31 Jan 2024

## Features

* Add support for Pebble Notices (`PebbleCustomNoticeEvent`, `get_notices`, and so on) (#1086, #1100)
* Add `Relation.active`, and excluded inactive relations from `Model.relations` (#1091)
* Add full support for charm metadata v2 (in particular, extended `ContainerMeta`,
  and various info links in `CharmMeta`) (#1106)
* When handling actions, print uncaught exceptions to stderr (#1087)
* Raise `ModelError` in Harness if an invalid status is set (#1107)

## Fixes

* Add Pebble log targets and checks to testing plans (#1111)
* CollectStatusEvent is now a LifecycleEvent (#1080)

## Documentation

* Update README to reflect charmcraft init changes (#1089)
* Add information on pushing locked/bind-mount files (#1094)
* Add instructions for using a custom version of ops to HACKING (#1092)

## Tooling

* Use pyproject.toml for building (#1068)
* Update to the latest version of Pyright (#1105)

# 2.9.0 - 30 Nov 2023

## Features

* Add log target support to `ops.pebble` layers and plans (#1074)
* Add `Harness.run_action()`, `testing.ActionOutput`, and `testing.ActionFailed` (#1053)

## Fixes

* Secret owners no longer auto-peek, and can use refresh, in Harness, and corrected secret access for non-leaders (#1067, #1076)
* Test suite adjustments to pass with Python 3.12 (#1081)

## Documentation

* Refresh README (#1052)
* Clarify how custom events are emitted (#1072)
* Fix the `Harness.get_filesystem_root` example (#1065)

# 2.8.0 - 25 Oct 2023

## Features

* Add `Unit.reboot()` and `Harness.reboot_count` (#1041)
* Add `RelationMeta.optional` (#1038)
* Raise a clearer exception when the Pebble socket is missing (#1049)

## Fixes

* The type of a `Handle`'s `key` was expanded from `str` to `str|None`
* Narrow types of `app` and `unit` in relation events to exclude `None` where applicable
* `push_path` and `pull_path` now include empty directories (#1024)
* Harness's `evaluate_status` resets collected statuses (#1048)

## Documentation

* Notes that status changes are immediate (#1029)
* Clarifies `set_results` maximum size (#1047)
* Expands documentation on when exceptions may be raised (#1044)
* Makes `pebble.Client.remove_path` and `Container.remove_path` docs consistent (#1031)

## Tooling

* Adds type hinting across the test suite (#1017, #1015, #1022, #1023, #1025, #1028, #1030, #1018, #1034, #1032)

# 2.7.0 - 29 Sept 2023

## Features

* Adds Unit.set_ports() (#1005)
* Type checks now allow comparing a `JujuVersion` to a `str`
* Rename `OpenPort` to `Port` (`OpenPort` remains as an alias)

## Documentation

* Reduces the amount of detail in open/close port methods (#1006)
* Removes you/your from docstrings (#1003)
* Minor improvements to HACKING (#1016)

## Tooling

* Extends the use of type hints in the test suite (#1008, #1009, #1011, #1012, #1013, #1014, #1004)

# BuildStream dependency analysis roadmap

The first priority is consistent answers across commands. A dependency path,
its role in a target, and its contribution to that target's size should agree.
Later milestones use these answers to explain changes and estimate their impact.

All workflows now use standalone commands from the `bst-tree` distribution.
They share the `bst_tree` Python package and snapshot formats. See the
[migration guide](MIGRATION.md) for replacements for the removed dispatcher.

## Current coverage and destination

| Workflow | Standalone commands | Status |
| --- | --- | --- |
| Capture a graph and input provenance | `bst-snapshot`, `bst-origin` | Available. |
| Compare closure membership and declared edge changes | `bst-closure-diff` | Standalone TUI, text and JSON available. Tested at 80×24 on generated graphs up to 50k elements. |
| Review changes and artifacts | [`bst-review`](README.md#unified-review) | Keyboard navigation, target context, input history, attached archive or report pairs and [cache history](README.md#reviewing-cache-history). |
| Apply dependency policy in CI | [`bst-lint`](README.md#dependency-policies-for-ci) | Configurable rules, [baseline comparisons](README.md#checking-regressions-against-a-baseline), growth budgets and JSON witnesses. |
| Compare graph structure and explain key changes | `bst-graph-diff`, `bst-key-explain` | [Group changes by cause](README.md#group-changes-by-candidate-cause) in text, JSON and the diff inspector. |
| Explain dependency membership | [`bst-why`](README.md#why-a-dependency-is-present) | Per-target roles, shortest paths, introducing edges and optional YAML locations. |
| Analyze consumers and simulate removals | [`bst-impact`](README.md#impact-analysis-and-removal-simulation) | Live and offline queries, in-memory edits, snapshot comparisons, text and JSON available. |
| [Find expensive dependencies](README.md#finding-expensive-dependencies) | `bst-optimize` | Strict key propagation, exclusive cold work, [dependency suggestions](README.md#reviewing-dependency-simplifications), combined edits and [historical rankings](README.md#recurring-rebuild-costs). |
| [Audit cache efficiency](README.md#auditing-cache-efficiency) | `bst-cache-audit` | Pre-build cache coverage, remote pulls, key changes and repeated job time. |
| [Analyze build time](README.md#analyzing-build-time-across-runs) | `bst-plan --run` | Observed and predicted critical paths, wall intervals, worker capacity, ranked savings and rerun checks. |
| [Plan local builds](README.md#planning-local-builds) | `bst-plan`, `bst-build-history` | Live and saved cache states, cold simulation, critical path and parallel estimates. |
| Inspect graph paths and select rebuild candidates | `bst-rdeps`, `bst-path`, `bst-paths`, `bst-chains`, `bst-rebuild-select` | Available. Rebuild selection reports candidates and does not execute a build. |
| Inspect inputs, sources, artifacts and sizes | `bst-inputs`, `bst-source-files`, `bst-artifact-files`, `bst-du` | Available. Validate live project behavior and existing integrations. |
| Browse and print a dependency tree | [`bst-browse`](README.md#navigation), [`bst-print`](README.md#headless-queries-and-inspection) | Interactive browser, text and JSON available. |

## P0 — Graph correctness and compatibility

- [x] Share phase-aware traversal across graph views, paths, reverse queries,
  tree search, rebuild selection, size accounting and diff witnesses. Keep
  the compact `KeyGraph` index for bulk closure and key analysis.
- [x] Treat each requested build root independently. Follow a single build
  edge and then runtime edges. Keep the two occurrences distinct when a
  dependency is also a requested root. Preserve declared types in JSON.
- [x] Check mixed build/runtime edges, cycles, nested targets, alternative
  routes and overlapping roots against an independent reference traversal.
- [x] Preserve scalar types in structural diffs, input explanations and
  provenance checks, including mappings nested in lists.
- [x] Show the selected target first in text comparisons with `--target`.
  Preserve global totals, existing JSON formats and `--check` semantics.

## P1 — Explain impact

- [x] Add `bst-impact` to identify direct and transitive consumers per target
  and role. Report observed cache key changes separately from graph
  reachability and actual build decisions.
- [x] Simulate removing elements, edges or individual roles in memory. Report lost
  dependencies and show an alternative path for each retained package.
  Check simulations against snapshots of equivalent project edits.
- [x] Add `bst-why` to explain a package's role, shortest paths, introducing
  edges and YAML origins where captured. Support stock BuildStream snapshots.
- [x] Group changes by observed input and candidate causes. Preserve multiple
  explanations and unexplained key changes. Link to evidence in the diff.

## P2 — Interactive review, CI checks and scale

- [x] Measure search and target switching in both closure views with long names
  at 80×24. [Generated snapshots](benchmarks/README.md) cover up to 50k elements.
- [x] Repeat closure and review measurements with live BuildStream snapshots,
  plugin inputs and YAML history using the [example project](benchmarks/README.md#live-project).
- [x] Provide standalone tree printing and browsing. Preserve reverse navigation,
  path search and links to inputs, sources and artifacts.
- [x] Build a shared keyboard-driven review UI for dependencies, resolved inputs,
  cache keys and artifacts. Preserve section diffs, target context, optional
  provenance and YAML history. Keep headless commands usable without Textual.
- [x] Add `bst-lint` with configurable CI rules for forbidden dependencies,
  unexpected runtime tools and cycles. Flag potentially redundant declarations
  for review because direct dependencies may carry additional configuration.
- [x] [Benchmark graphs of 1k, 10k and 50k elements](benchmarks/README.md).
  Keep the JSON schema unchanged. See [P12](#p12--snapshot-storage-and-memory)
  for measurements of detailed snapshots and selective reads.

## P3 — Build history and migration

- [x] [Estimate rebuild time](README.md#estimating-rebuild-time) from successful
  BuildStream jobs. Report sample ranges, coverage, missing elements, serial
  work and critical path. Count changed keys once across compared targets.
- [x] [Document legacy command and output mappings](MIGRATION.md). Check pipx,
  regular Python installations, live builds, old snapshots, CI and interactive use.
- [x] Migrate the headless smoke script and CAS consumers. Check for legacy
  invocations in CI.
- [x] Review the package name independently. Keep the existing distribution
  and Python namespace for installs and imports.
- [x] Remove the `bst-tree` executable, dispatcher and compatibility options.
  Verify that pip and pipx only expose the standalone graph commands.

## P4 — Local build planning

- [x] Record optional cache states alongside strict keys with `bst-snapshot --cache-state`.
  Preserve old snapshots and keep local cache changes out of graph diffs.
- [x] Plan local artifact requirements with `bst-plan` across multiple targets
  and all four dependency selections. Preserve runtime staging for cache hits.
- [x] Expose blocked and unknown jobs, retry and cold-cache scenarios, JSON
  reports and a CI check. Verify the prediction before and after a real build.
- [x] Use measured timings for the critical path and a bounded parallel schedule.
  Withhold totals for incomplete plans and missing measurements.

## P5 — Validate and review build plans

- [x] [Compare predictions with observed jobs](README.md#checking-a-prediction-against-a-build-log)
  in `bst-plan`. Accept saved plans and pre-build snapshots. Separate unexpected
  builds, successful pulls, failures, skips and missing evidence in incomplete logs.
- [x] Verify mixed local builds and remote pulls, plus an already warm cache.
  Provide a CI exit status and JSON details including logged key mismatches.
- [x] Add plan comparison to `bst-review`. Keep aggregate counts across selected
  roots, filter discrepancies and follow jobs to cache keys and resolved inputs.

## P6 — Dependency optimization

- [x] Rank dependencies by the cost of a strict key change using measured
  job medians and explicit coverage. Count shared consumers only once.
- [x] Identify the cold work exclusive to each edge across selected roots.
  Keep potentially redundant roles separate and show alternative paths and
  declaration origins where available.
- [x] Simulate combined node, edge and role removals without editing YAML.
  Compare candidate rebuilds, cold jobs, critical paths and parallel schedules.
- [x] Compare rankings with repeated graph traversals and live project edits.
  [Benchmark the ranking](benchmarks/README.md#dependency-ranking) on 50k elements.

## P7 — Recurring rebuild costs

- [x] Compare adjacent strict snapshots, select a dated window and rank
  dependencies by change frequency and measured serial work.
- [x] Rank build roles separately. Account for shared causes, independent edits,
  staged runtime dependencies, unresolved keys and incomplete timings.
- [x] Explain individual intervals and replay combined removals in memory.
  Report actual coverage, historical candidates and excluded observations.
- [x] Check against independent replay on randomized graphs, real BuildStream
  key changes and a [50k-element series](benchmarks/README.md#snapshot-series).

## P8 — Cache efficiency and repeated builds

- [x] Pair strict pre-build snapshots with scheduler logs. Measure local
  availability across selected roots separately from observed pulls and builds.
- [x] Distinguish changed keys, unchanged keys with changed cache state,
  failed or skipped pulls and conflicting evidence. Explain individual
  elements through local changes and staged build inputs.
- [x] Rank repeated successful jobs by recorded serial time. Separate full
  log keys from snapshot-supported prefixes and exclude ambiguous matches.
- [x] Add dated windows, JSON output, CI checks and coverage for headless
  installs, warm caches, remote pulls and repeated builds in isolated caches.

## P9 — Interactive cache review

- [x] Open ordered snapshot and log pairs with `bst-review --run`. Share audit
  classifications and date windows with `bst-cache-audit`.
- [x] Filter repeats, pulls and unverified jobs. Inspect whole runs including
  warm-cache and incomplete sessions. Page and search across all results.
- [x] Compare a repeat to its earlier matching build or its preceding run.
  Follow the element to keys, inputs and paths, reset plans for the selected
  pair and bind the ending log. Preserve the audit cursor and filters.
- [x] Check navigation at 80×24 and 140×36, changing roots, stale input
  files and searches beyond the first 200 rows.

## P10 — CI regression checks

- [x] Compare the same dependency policy against a baseline snapshot and a
  current snapshot or live project. Gate only new findings and report
  existing and resolved issues separately in [`bst-lint`](README.md#checking-regressions-against-a-baseline).
- [x] Detect new runtime members and tools, newly cyclic edges and redundant
  roles. Keep identity independent of the witness path and YAML line.
  Show a changed edge with its source location when available.
- [x] Add per-target [growth budgets](README.md#growth-budgets) for runtime
  dependency counts, logical artifact bytes, cold critical path and strict
  rebuild candidates. Reject incomplete evidence for enabled budgets.
- [x] Cover threshold boundaries, role changes, alternate routes, overlapping
  roots, live edits, headless CI and randomized cycle checks.

## P11 — Build time analysis

- [x] [Compare predictions with observed critical paths](README.md#analyzing-build-time-across-runs)
  over ordered snapshot/log pairs. Only train on prior complete runs.
- [x] Separate dependency readiness, waits at builder capacity, successful
  pulls and overlapping work with [timestamped logs](examples/timing.conf).
  Leave unexplained intervals and unavailable measurements explicit.
- [x] Rank single-job savings with alternative critical paths. Compare each
  recommendation with the next equivalent run. Check the ranking against
  independent replays on randomized graphs and exercise live repeated builds.

## P12 — Snapshot storage and memory

- [x] [Measure load time, peak RSS and disk usage](benchmarks/README.md#snapshot-storage)
  on snapshots with input histories, a live BuildStream project in CI and
  series of up to 100 snapshots.
- [x] Support [plain JSON, gzip and packed snapshots](README.md#snapshot-storage)
  with offline conversion. Use the ZIP directory as a persistent section
  index so graph queries skip input history without a separate cache.
  Verify identical reports on mixed inputs and preserve snapshot versions 1–3.

## P13 — Dependency simplification

- [x] [Suggest role changes and edge removals](README.md#reviewing-dependency-simplifications)
  with target paths, optional YAML locations and savings relative to the original
  graph. Separate structural simplifications from build input experiments.
- [x] Check surviving paths after applying the selected batch in memory.
  Report individual and combined costs and lost inputs. Verify scope preservation
  on random graphs and compare with controlled project edits in BuildStream CI.
  Analysis never writes YAML.

## P14 — Public API and JSON stability

- [x] Publish [Python API v1](API.md#python-interface) and
  [versioned JSON schemas](src/bst_tree/report-schemas.json) for all 22
  headless tools. Document exit statuses, partial reports and unknown measurements.
- [x] Run [contract fixtures](tests/contracts/cases.json) against installed
  commands and test independent Python imports, saved plan comparisons and
  size budgets. Verify that headless wheels include the schemas.

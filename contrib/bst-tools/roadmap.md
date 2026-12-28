# BuildStream dependency analysis roadmap

P0–P14 are complete. See the [previous roadmap](https://github.com/Mephistophiles/buildstream/blob/4e524613094d612ee8e3859f2f59ad78fa7a9bff/contrib/bst-tree/roadmap.md)
for delivered features and the [architecture review](ARCHITECTURE.md) for
the evidence behind this plan. Checked items have shipped on the branch.

P21 delivers a single wheel with 32 standalone executables and the supported
Python API. P22 shares artifact access across commands. P23 integrates ELF,
SBOM, usage and artifact review. P24 shares CLI options and keeps the
legacy CAS commands as in-process aliases.

| Order | Outcome | Depends on |
| --- | --- | --- |
| P15 · complete | Trust saved reports and detect incompatible CI evidence | Existing v1 contracts |
| P16 · local v1 | Observe a real `bst build` and measure coverage | Standalone collector and offline replay |
| P17 · advisory v1 | Explain use of each staged dependency | P15 identity checks and P16 traces |
| P18 · complete | Follow static and shared libraries into an image | P16 identities and P17 file attribution |
| P19 · complete | Separate planning, graph traversal and validation | Independent, split out while touching affected modules |
| P20 · complete | Bound offline reads and reduce repeated graph work | Independent, apply reader limits before large trace imports |
| P21 · complete | Consolidate seven distributions into `contrib/bst-tools` | P19 import checks and P20 baselines |
| P22 · complete | Share inventory, ownership and CAS reads | P21 |
| P23 · complete | Connect ELF, SBOM, usage and artifact review | P22 |
| P24 · complete | Unify CLI options and preserve legacy CAS commands | P21–P23 |

Keep [standalone commands](README.md#commands), [API v1](API.md), existing
report contracts and snapshot versions 1–3. New evidence is opt-in. Avoid
requiring BuildStream, a local CAS, tracing privileges or a TUI for replay.

## P15 — Report integrity and comparable evidence

- [x] Start with the [saved-plan reproduction](ARCHITECTURE.md#a1-a-successful-comparison-can-produce-invalid-json--p15).
  Validate the required fields, types and group invariants before comparing.
  Normalize a missing legacy element key to `null`. Preserve unknown additions.
- [x] Exercise saved inputs through the installed command and validate every
  successful JSON result against its published schema. Cover partial plans,
  older name-only plans, malformed fields and mismatched log keys.
- [x] Define shared matching, conflicting and unknown outcomes for project
  context, options, strictness, BuildStream version and artifact identity.
  Add an opt-in context check for `bst-lint --baseline`. Keep intentional
  cross-configuration comparisons available.
- [x] Tag new timing samples with context using a versioned format. Keep v1
  readable and make pooling across unknown contexts explicit.

**Verified** — malformed plans exit 2, valid deviations under `--check` exit 1
and consistent plans exit 0. A mixed-architecture fixture exposes the
context mismatch and cannot silently influence a strict timing estimate.

## P16 — Observe local builds

The [first experiment](BUILD_TRACE.md#first-experiment) runs in Linux CI.
It uses one BuildBox action and a generated Ninja project with Clang and LLD.

- [x] Capture actual staged owners and command batches, then compare them
  with child process, file access and linker observations. Record gaps.
- [x] Ship [bst-trace](README.md#tracing-local-builds) with bounded v1
  recording, per-attempt coverage, redaction and offline replay fixtures.
- [x] Compare ordinary, traced and warm runs. Record wall time, peak RSS
  when available, trace bytes, element keys and output digests.
- [x] Count dropped records and unresolved syscall lines. Test retries and
  multiple targets in CI. Exercise interleaving, interruptions and unavailable
  remote evidence with offline tests. Filter the live stream through a FIFO.
- [x] Check cancellation and missing sandbox tools on a live Linux runner.
  Remote worker-side tracing remains deferred.

**Done when** a nested compiler and linker can be attributed to the right
element and staged input. The deterministic fixture retains identical keys
and outputs. Cache hits, unavailable collectors and incomplete traces carry
a reason. If full observation is infeasible, limit the first release to
positive witnesses and keep negative recommendations disabled.

## P17 — Review potentially unused build dependencies

- [x] Ship [bst-usage](README.md#reviewing-build-dependency-usage) with
  forward and reverse lookup by consumer, provider and staged file. Report
  executed and opened paths, ambiguous owners and all direct build roots.
- [x] Test an unobserved header provider in a disposable Linux build.
  Compare output digests after a clean rebuild without it and check that
  another source configuration opening that header protects the provider.
- [x] Distinguish execution, opens, descriptor reads and metadata probes
  with [file access tracing](BUILD_TRACE.md#trace-v1). Protect providers
  issuing integration commands. Preserve unknown ownership on overlaps
  and explain transitive inputs from the staging ledger.
- [x] Feed [trace candidates](README.md#simulating-unobserved-build-roles)
  to `bst-optimize` and `bst-impact`. Intersect attempts before ranking.
  Show lost inputs, surviving paths, role changes and predicted savings.
- [x] Offer [advisory baseline findings](README.md#checking-build-usage-in-ci)
  in `bst-lint` only with comparable coverage. Protect other configurations
  and suppress both new and resolved findings on missing evidence.

**Done when** the fixture identifies a deliberately unused input and
preserves a header-only provider, a generator, a transitive runtime input
and a dual-role edge's runtime use. Confirm the candidate with a disposable
clean rebuild and tests. A second architecture that uses it stays protected.

## P18 — Link provenance and SBOM

- [x] Join GNU ld and ELF LLD archive sections, staged archive opens and
  [bst-elf](docs/elf.md) contexts to one final tar inventory in
  [bst-sbom](README.md#following-libraries-into-an-image). Keep explicit
  strip/objcopy steps and unresolved requirements visible.
- [x] List affected binaries by provider SHA-256 and explain the origin of
  a shipped file within one image. Exercise the [Linux fixture](benchmarks/sbom_live.py).
- [x] [Search across images](README.md#searching-multiple-images) by provider
  digest, file or ELF requirement. Keep each image's evidence independent.
- [x] Extend [link evidence](BUILD_TRACE.md#p18-where-did-the-library-go)
  to LLVM Full LTO, ThinLTO, GCC, GNU-style library scripts and ambiguous
  transformations. Exercise [real toolchains](benchmarks/sbom_lto.py).
- [x] Export and validate [SPDX 2.3 JSON](README.md#exporting-spdx-and-checking-image-regressions)
  alongside the evidence report. Compare images and surface newly unresolved
  providers with coverage using `bst-sbom --baseline FILE --check`.

**Verified** — a fixture traces an archive member through a shared library
to a shipped executable. Tests cover a stripped copy, a discarded member,
`--as-needed`, an unresolved provider and a plugin. A build tool absent
from the image stays out of the shipped inventory.

## P19 — Separate CLI, graph operations and validation

- [x] Move command handling to [plan_cli](src/bst_tools/tree/plan_cli.py) and
  [build_history_cli](src/bst_tools/tree/build_history_cli.py). Share text rendering
  outside the analyses and validate saved plans independently of command options.
- [x] Extract typed JSON equality, keep full v3 provenance checks, and move
  alternative paths, roles and scopes to [traversal](src/bst_tools/tree/traversal.py).
- [x] Check [static imports](tests/tree/test_imports.py) inside functions and
  optional branches. Guard analysis modules against transitive dependencies
  on commands, rendering, UI and execution.

**Verified** — the [two observed cycles](ARCHITECTURE.md#a4-two-dependency-cycles-cross-responsibilities--p19)
are gone. The installed commands, Python API v1 and JSON contracts are unchanged.

## P20 — Bound memory and repeated work

- [x] Bound expanded bytes, record size and temporary disk usage for offline
  inputs. Test JSON, gzip, packed snapshots, trace streams and stdin. Preserve
  selective packed reads and clean up on cancellation.
- [x] Benchmark full `bst-review` initialization and pair changes, suggestion
  replay at fixed and unlimited counts, and `bst-du` on deep chains. Publish
  wall time, peak RSS and operation counts with the [benchmarks](benchmarks/README.md).
- [x] Share indexes within one comparison and avoid rebuilding unaffected
  adjacency for each proposal. Compare against full replay on random graphs.

**Verified** — [resource tests](tests/tree/test_resources.py) compare independent
edits with full simulation on 60 mixed-role DAGs. Review builds one key index
per side. Both 1,000-input runs build adjacency three times. Single chains in
`bst-du` reuse suffix sizes. [Snapshot limits](README.md#snapshot-read-limits)
preserve selective reads and release temporary storage on cancellation.

## P21 — One distribution and independent commands

- [x] Inventory the entry points, extras, JSON fixtures, exit codes, CI jobs
  and downstream imports of `bst-tree`, `bst-cas`, `bst-elf`, `bst-blame`,
  `bst-grep`, `bst-diff` and `bst-tools-core`. Keep old wheels as references.
- [x] Use a single `contrib/bst-tools/pyproject.toml` and a `src/bst_tools`
  package organized by domain. Keep graph, build, analysis, search, artifacts,
  CAS, ELF and SBOM code independent of CLI and TUI modules. Preserve
  `bst_tree.api` v1 through a compatibility module.
- [x] Support base, `cas`, `elf`, `tui`, `trace` and `all` installations. Load
  protobuf, pyelftools, Textual and BuildStream only where needed. Keep
  external analyzers optional and explain missing dependencies at invocation.
- [x] Migrate the [pipx installer](../install-bst-tools.sh) and CI together.
  Check existing environments named `bst-cas`, executable ownership, upgrades,
  rollback and clean installs before removing legacy packaging.

**Verified** — [one wheel](pyproject.toml) exposes the same 32 commands.
The [base install](tests/core/headless_smoke.py) runs offline workloads
without optional packages. The [compatibility module](src/bst_tree/api.py)
re-exports the v1 objects, including the original schema lookup. The
[upgrade guide](docs/core.md) documents migration from the last seven-wheel
revision and rollback to a complete legacy environment.

## P22 — Common artifact and CAS access

- [x] Give `bst-du`, `bst-elf`, `bst-blame`, `bst-grep` and artifact comparisons
  a common API for inventories, content streams and provider identities.
  Support local CAS, saved archives and explicit live checkout.
- [x] Centralize cache discovery, batch loads, digest reuse and missing-data
  reporting. Keep indexed historical trees separate from current owners.
  Preserve local-only behavior and expose when a checkout may fetch data.
- [x] Retain CAS maintenance and project-free search. Test stale records,
  missing blobs, concurrent eviction, duplicate paths and cancellation.

**Verified** — [provider tests](tests/cas/test_artifacts.py) compare file
identity, size and content across live export, tar and CAS, exercise eviction
and cancellation, and keep historical digests separate from current owners.
The [BuildStream integration test](tests/cas/test_cas_live.py) exercises all
five consumers. See [artifact access](docs/artifacts.md) for source selection,
checkout behavior and limits of CAS metadata.

## P23 — Connect related analyses

- [x] Let `bst-sbom` call the ELF analyzer directly on the same inventory.
  Keep `--elf` replay, loader profiles, root-specific resolution and explicit
  coverage when ELF analysis is absent.
- [x] Share owner lookup between `bst-blame` and `bst-usage`. Retain staging
  order, ambiguous providers and trace coverage when reasoning about use.
- [x] Let `bst-review` compare artifacts through the `bst-diff` library.
  Keep saved reports and cancellation of optional external analyzers.

**Verified** — [ELF and SBOM](tests/elf/test_cli.py) agree for direct and
saved analysis, including multiple images, missing libraries, restricted roots
and unreadable ELF files. [Ownership tests](tests/tree/test_usage.py) cover
late overlaps, repeated stages and incomplete traces. [Review tests](tests/tree/test_review.py)
cover saved reports, on-demand analyzers and cancellation. [CAS review](tests/cas/test_artifacts.py)
uses explicit files-tree digests without resolving a live owner.

## P24 — Consistent CLI and wrapper migration

- [x] Align project options, output selection, checks and diagnostics where
  semantics agree. Preserve the difference between BuildStream `--deps`
  selection and graph `--scope`, and between JSON Lines and JSON documents.
- [x] Route `bst-cas blame`, `elf`, `grep`, `grep-sources` and project-scoped
  `find` through shared implementations. Preserve automatic CAS discovery,
  glob normalization, output and exit status. Keep index-only `find`,
  `index`, `index-cache`, `stats` and `prune`.
- [x] Publish a migration table and test legacy invocations in CI before
  deprecating aliases. Document compatibility windows before removal.

**Verified** — [headless wheel checks](tests/core/headless_smoke.py) cover
help and version output for every command. [Report contracts](tests/tree/test_contracts.py)
check JSON aliases. [Consumer tests](tests/cas/test_consumers.py),
[cached source searches](tests/cas/test_cache.py) and the
[live CAS test](tests/cas/test_cas_live.py) compare legacy and standalone
invocations. The [migration table and compatibility window](docs/cli.md#migrating-bst-cas-commands)
document the supported spellings. No alias is deprecated.

## Deferred

Revisit worker-side remote tracing after local coverage is measured.
Keep runtime loader tracing, automatic dependency edits and additional
SBOM formats outside the first implementation.

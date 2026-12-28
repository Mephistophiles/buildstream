# BuildStream dependency analysis roadmap

P0–P14 are complete. See the [previous roadmap](https://github.com/Mephistophiles/buildstream/blob/4e524613094d612ee8e3859f2f59ad78fa7a9bff/contrib/bst-tree/roadmap.md)
for delivered features and the [architecture review](ARCHITECTURE.md) for
the evidence behind this plan. Checked items have shipped on the branch.

The next goal is to follow a dependency from declaration through staging,
actual use and linking into a shipped image. A user should be able to ask
which build inputs deserve a removal experiment and which shipped binaries
contain or require a given library.

| Order | Outcome | Depends on |
| --- | --- | --- |
| P15 · complete | Trust saved reports and detect incompatible CI evidence | Existing v1 contracts |
| P16 · local v1 | Observe a real `bst build` and measure coverage | Standalone collector and offline replay |
| P17 · advisory v1 | Explain use of each staged dependency | P15 identity checks and P16 traces |
| P18 · complete | Follow static and shared libraries into an image | P16 identities and P17 file attribution |
| P19 · complete | Separate planning, graph traversal and validation | Independent, split out while touching affected modules |
| P20 · resource limits | Bound offline reads and reduce repeated graph work | Independent, apply reader limits before large trace imports |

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
  [bst-elf](../bst-elf/README.md) contexts to one final tar inventory in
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

- [x] Move command handling to [plan_cli](src/bst_tree/plan_cli.py) and
  [build_history_cli](src/bst_tree/build_history_cli.py). Share text rendering
  outside the analyses and validate saved plans independently of command options.
- [x] Extract typed JSON equality, keep full v3 provenance checks, and move
  alternative paths, roles and scopes to [traversal](src/bst_tree/traversal.py).
- [x] Check [static imports](tests/test_imports.py) inside functions and
  optional branches. Guard analysis modules against transitive dependencies
  on commands, rendering, UI and execution.

**Verified** — the [two observed cycles](ARCHITECTURE.md#a4-two-dependency-cycles-cross-responsibilities--p19)
are gone. The installed commands, Python API v1 and JSON contracts are unchanged.

## P20 — Bound memory and repeated work

- [ ] Bound expanded bytes, record size and temporary disk usage for offline
  inputs. Test JSON, gzip, packed snapshots, trace streams and stdin. Preserve
  selective packed reads and clean up on cancellation.
- [ ] Benchmark full `bst-review` initialization and pair changes, suggestion
  replay at fixed and unlimited counts, and `bst-du` on deep chains. Publish
  wall time, peak RSS and operation counts with the [benchmarks](benchmarks/README.md).
- [ ] Share indexes within one comparison and avoid rebuilding unaffected
  adjacency for each proposal. Compare against full replay on random graphs.

**Done when** the [review probe](ARCHITECTURE.md#a5-repeated-graph-work-in-review-and-optimization--p20)
needs at most one key index per side, the 1,000-input case avoids full
adjacency reconstruction per candidate, and report equality holds. Over-budget
inputs fail explicitly without partial success or leftover temporary files.

## Deferred

Revisit worker-side remote tracing after local coverage is measured.
Keep runtime loader tracing, automatic dependency edits and additional
SBOM formats outside the first implementation.

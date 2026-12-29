# Architecture review of bst-tools after P37

Reviewed 2026-12-29 at [a2da1d2](https://github.com/Mephistophiles/buildstream/tree/a2da1d271ecd1e5f0196b70335ac7c6c9378a889/contrib/bst-tools).
[Roadmap P38–P44](roadmap.md#next-stages) · [P24 review](#architecture-review-of-bst-tools-after-p24) ·
[P14 review](#historical-review-after-p14)

**Start with runtime selection.** On Linux a fresh pipx install already
contains the BuildStream needed for recording. A live snapshot can still
fail to find `bst`. With a second installation on PATH the snapshot and
the trace can use different versions and plugins. That matters because the
commands that suggest dependency changes disagree on which traces to trust.

Keep one distribution, standalone commands, the headless Python API and
offline replay. Keep the version pin around the recorder's private
BuildStream interfaces. A shared decision about which executable to run
belongs in the live adapter. Evidence checks belong in the readers and
analysis code so they also work on machines with no BuildStream installation.

## P37 baseline and verification

- Counted 33 [entry points](pyproject.toml). The static graph from the
  [import tests](tests/tree/test_imports.py) has 147 `bst_tools` modules,
  493 internal import edges and no cycles. Including `bst_tree` gives 149
  modules and 494 edges. The project adapter is reachable from 25 entry
  points including local imports. This measures potential impact, not
  which invocations start a process. The trace worker starts separately.
- P34 checks the output of traced attempts and gaps on known assembly
  routes. P35 keeps scoped queries separate from declarations. P36
  reduces repeated usage analysis. P37 splits SBOM command modes and
  [shares release comparison](src/bst_tools/tree/release_review.py) between
  frontends. Extend those boundaries instead of adding another frontend.
- Ran the suite on Linux with Python 3.12 (1,186 passed, 20 skipped) and
  the [base wheel exercise](tests/core/headless_smoke.py) separately.
  Used an isolated pipx home for the installation test below. Live builds,
  the fork's provenance backend and a private strace rebuild were outside
  this local run. The release and graph probes use synthetic data.

## Which environment runs each operation today?

| Operation | Runtime at P37 | What the user must supply |
| --- | --- | --- |
| Saved graph, journal replay, offline release comparison | Base wheel, no live engine | Saved inputs. Python callers need the package in their own environment. |
| Live snapshot, source query, artifact checkout | [Project commands](src/bst_tools/core/project.py) and [inspection](src/bst_tools/tree/inspection.py) invoke `bst` on PATH | An accessible CLI with the project's plugins |
| Record a build | [Recorder](src/bst_tools/tree/trace_cli.py) starts [its worker](src/bst_tools/tree/trace_backend.py) with its own Python and BuildStream 2.8.2 | Project plugins in that environment, a usable local backend and tracing prerequisites |
| YAML history | [Provenance selection](src/bst_tools/tree/adapter.py) prefers the [private fork launcher](install-provenance.sh), then tries `bst` | A backend supporting the provenance extension and its own plugins |

None of these requires installing Python packages into system Python.
A separate pipx installation of BuildStream can supply the PATH command.
Injecting a plugin into that installation does not make it importable by
the recorder. The Linux installer enables recording by default. System
call collection still needs `--syscalls` or `--file-access`. Native tools
such as `rg`, sandbox support and a working strace for file observations
remain separate requirements for the modes that use them.

## Findings after P37

### A14. A fresh installation can record with an engine it cannot find for queries

**Reproduced · P38.** On Linux x86-64, use a fresh pipx home with its bin
directory on PATH, no other `bst`, and an installed system strace. From
the checkout root, with an absolute path to an empty scratch directory in `$project`, run

```sh
./contrib/install-bst-tools.sh --system-strace
"$(pipx environment --value PIPX_LOCAL_VENVS)/bst-tools/bin/bst" --version
mkdir -p "$project/elements"
printf 'name: runtimecheck\nmin-version: 2.0\nelement-path: elements\n' > "$project/project.conf"
printf 'kind: manual\n' > "$project/elements/app.bst"
(cd "$project" && bst-snapshot app.bst)
```

The private command printed 2.8.2. The snapshot exited 2 with
`[Errno 2] No such file or directory: 'bst'`. Temporarily adding the
private bin directory for that process reached BuildStream, where this
host denied an AF_UNIX socket. That second failure is independent. A
successful live snapshot still needs a capable CI runner.

[Link publication](pipx_links.py) deliberately keeps `bst` private.
[CI](../../.github/workflows/bst-tools-core.yml) verifies that property
and the recorder pin. Neither check exercises this live query.
`command_base()` uses a literal command name. [Blame](src/bst_tools/blame/cli.py)
and [grep](src/bst_tools/grep/cli.py) also check PATH themselves. Changing
only the command builder would leave those checks inconsistent.

### A15. A trace rejected by lint can still support a suggestion

**Reproduced · P39.** Load [after.json](tests/tree/contracts/after.json),
set snapshot metadata to project `probe`, version `2.8.2`, options `{}`,
and keep its strict flag and keys. Read a fresh copy of
[tool-only.jsonl](tests/tree/contracts/tool-only.jsonl) for each operation.
The journal reports BuildStream 2.8.0.

| Operation on `app.bst` | Observed result |
| --- | --- |
| [Replay](src/bst_tools/tree/trace.py) and [usage](src/bst_tools/tree/usage.py) | Replay accepted. Usage labels `lib.bst` unobserved. |
| [Impact](src/bst_tools/tree/usage_review.py) and [optimization](src/bst_tools/tree/optimization.py) | Both include `lib.bst` in `usage.eligible`. |
| [Single-revision lint](src/bst_tools/tree/lint_usage.py) | Rejects the journal because the BuildStream version differs. |

Reading historical events is useful. The risk arises when a missing
observation becomes a suggestion to remove a dependency. Matching keys
and strictness alone do not satisfy lint's version rule. The v1 run
header also lacks project options and plugin identity. Keep positive
observations visible and make eligibility a shared, explicit decision.
This probe does not establish that the dependency is actually unused.

### A16. Host checks cannot establish project plugin readiness

**Coverage gap · P40.** The clean tools environment contained BuildStream
2.8.2 and no additional BuildStream plugin distributions. The optional
provenance installer pins two plugin packages separately.
[Doctor](src/bst_tools/tree/doctor.py) warns about missing host tools.
Its `--check` concerns tracing and its [probe](src/bst_tools/tree/doctor_probe.py)
uses a disposable project. Neither verifies that the user's target loads
with the selected engine. Report separate results for runtime availability,
project loading and actual build observation. Project loading can execute
plugin code and should require an explicit request.

### A17. Link rollback and environment recovery have different boundaries

**Code inspection · P41.** The [installer](../install-bst-tools.sh) stages
public links, but `--force` updates the named pipx environment before
strace preparation, injection and the dependency check. Existing links
may already point there. `--rollback` restores retained legacy `bst-cas`
links. It cannot restore a previous version of that same environment.
Optional provenance installation runs after publication.

[Wheel selection](build_strace.py) checks the supplied wheel's filename
and existence and reuses a cache entry by name. That does not identify
the build recipe or authenticate a supplied file. Treat supplied wheels
as operator inputs and test recovery with injected failures. No damaged
user installation was observed.

### A18. Two incomplete plans can agree on every reported destination

**Reproduced, documented limit · P42.** Reuse the
[three-repository fixture](tests/core/release_workflow.py). Leave the
archives and config steps intact. Omit the copy to `/opt/codec.dat` from
**both** plans. Compare `base:img` at `/usr/share/codec.dat` with
`require_complete=True`. The only row is the unchanged SDK, coverage is
complete and status is 0. Querying the product destination directly gives
`unmapped-destination`.

[P34 checks paths reached on either side](docs/release-review.md#partial-packaging-plans).
A release owner asking whether all required product paths were explained
needs an independent list of destinations. Inferring a copy from equal
bytes would hide precisely the missing evidence.

### A19. A compiler change can disappear from the release diff

**Reproduced · P43.** Publish two copies of the
[comparison fixture](tests/tree/test_release_compare.py) with only the
declared clang version changed from 17.0.6 to 22.1.3. Keep the same
archives, revisions and runs. The pinned scopes differ. Comparing
`base:img` returns one unchanged row, complete coverage and status 0.

[Build records](src/bst_tools/tree/release_records.py) validate optional
`tools` and `snapshot`. [Scope collection](src/bst_tools/tree/release_scope.py)
drops both from the output projection, and [comparison](src/bst_tools/tree/release_compare.py)
does not include them in build identity. Expose declared metadata changes
separately from changed bytes and verified input relations. A declared
compiler version alone cannot prove which binary produced a file.

### A20. Live paths retain a full predecessor map per root

**Measured on synthetic graphs · P44.** Give each of N roots a build
edge to the first of N libraries connected by run edges. Construct
[`Paths.for_scope`](src/bst_tools/core/project.py) in build scope and
request only the first library. Count entries in the predecessor maps
before rendering the N two-node answers.

| N | Stored entries | Returned paths |
| ---: | ---: | ---: |
| 250 | 62,750 | 250 |
| 500 | 250,500 | 500 |
| 1,000 | 1,001,000 | 1,000 |

This is N × (N + 1) retained entries for that shape. P36 optimized a
different caller. There is also semantic drift. On a synthetic cycle
with A building against B, B requiring A at runtime and A requiring C
at runtime, [snapshot traversal](src/bst_tools/tree/traversal.py) reaches
C via A → B → A → C in build scope. The live helper visits A only once
and returns no path. This tests traversal state, without assuming that
BuildStream accepts such a project. Share scope transitions below both
callers and keep their output contracts independent.

---


## Architecture review of bst-tools after P24

Reviewed 2026-12-28 at [8e191b8](https://github.com/Mephistophiles/buildstream/tree/8e191b8b28818a54f873735e7c39491d62c8a744/contrib/bst-tools).
[P25–P33](roadmap.md#release-tracking-and-shared-analysis) · [Three-image SBOM exercise](docs/sbom.md#three-image-exercise) ·
[Historical review](#historical-review-after-p14)

**Decision.** Keep one wheel and standalone commands. Fix saved evidence
validation first. Add explicit producer and consumer records beside existing
reports, then connect them through a small offline query layer. Keep the
declared BuildStream graph, observed execution, shipped contents and release
relationships separately queryable. They answer different questions and
have different rules for a negative answer.

## Scope and method

Reviewed the [entry points](pyproject.toml), application modules, headless
API, optional adapters, installer, fixtures and eight bst workflows. The
audit covers all 32 commands in the wheel. The separate MC plugin and other
contrib utilities are outside it. The baseline is the published P24 tree.

- Local suite on Python 3.12.16 with the reviewed source first on
  `PYTHONPATH` and installed entry points. **879 tests passed and 21 were skipped.**
  Live project, external analyzer and fork-specific cases were skipped.
  The [baseline commit](https://github.com/Mephistophiles/buildstream/commit/8e191b8b28818a54f873735e7c39491d62c8a744)
  also passed its 20 GitHub jobs. No production repositories or release
  histories were used to infer adoption or coverage.
- Counted every Python module below `src/bst_tools`, including package
  initializers. Applied the [tree import test](tests/tree/test_imports.py)
  resolution rules to module and function-local imports across the wheel.
  Found 106 modules, 346 distinct directed internal imports and one cyclic
  pair. This measures static dependencies, including optional branches.
- Exercised saved reports, a repacked archive, three nested images, a
  deliberately mismatched review attachment and repeated inventory search.
  Findings below distinguish reproductions from design risks.

## Command coverage

| Surface | Current boundary worth keeping | Next decision |
| --- | --- | --- |
| `bst-snapshot`, `bst-print`, `bst-browse` | [Capture](src/bst_tools/tree/adapter.py), [storage](src/bst_tools/tree/storage.py) and graph-only reads support offline replay. | Keep portable graphs. Attach source revision and build identity separately. |
| `bst-rdeps`, `bst-path`, `bst-paths`, `bst-chains`, `bst-why`, `bst-rebuild-select` | [Traversal](src/bst_tools/tree/traversal.py) distinguishes declared roles, scoped paths and selected targets. | Keep `--scope` local to that graph. A path through a build tool cannot prove shipment. |
| `bst-graph-diff`, `bst-closure-diff`, `bst-key-explain`, `bst-review` | [Semantic comparison](src/bst_tools/tree/semantic.py) and [artifact sessions](src/bst_tools/diff/artifacts.py) serve complementary views. | Carry attachment identity and verification state into review. Keep analysis usable without Textual. |
| `bst-inputs`, `bst-source-files`, `bst-artifact-files`, `bst-origin` | [Inspection](src/bst_tools/tree/headless_inspection.py) separates metadata, checkout and pull. [Origin](src/bst_tools/tree/origin.py) can replay captured provenance. | Reuse declaration locations. Record pinned source and resolved artifact separately. Exclude private build inputs from public bundles. |
| `bst-plan`, `bst-build-history`, `bst-cache-audit` | [Context](src/bst_tools/tree/context.py) separates comparable inputs, key prefixes and full identity. Cache status is an observation. | Keep predicted, scheduled, cached and actually published outputs distinct. Bound imported plans and histories. |
| `bst-lint`, `bst-impact`, `bst-optimize` | [Trace comparison](src/bst_tools/tree/lint_usage.py) already withholds findings on insufficient coverage. Simulations preserve the original graph. | Apply the same discipline to release changes. Isolate policy and cost functions from command rendering. |
| `bst-cas`, `bst-du`, `bst-blame`, `bst-grep` | [Artifact access](docs/artifacts.md) shares reads and keeps multiple providers for identical trees. Grep and blame have stream summaries. | Keep observed owner, staging order, content equality and current cache availability distinct. Validate streams through their final summaries. |
| `bst-diff`, `bst-elf` | [Diff](src/bst_tools/diff/artifacts.py) bounds external tools. [ELF](src/bst_tools/elf/analysis.py) models target loader contexts without executing files. | Publish companion report contracts. Preserve root and profile when attaching resolution evidence. |
| `bst-trace`, `bst-usage`, `bst-sbom` | [Trace replay](src/bst_tools/tree/trace.py), [usage](src/bst_tools/tree/usage.py) and [SBOM](src/bst_tools/tree/sbom.py) retain separate evidence. | Join specific builds and packaging operations to outputs. Keep reads, links and containment distinct. |

## Findings and priorities

### A7. Saved SBOM search can emit an invalid success report

**Correctness, P25.** Run the [three-image fixture](docs/sbom.md#three-image-exercise)
and change only one coverage field in a copy of `image1.json`.

```sh
python3 - <<'PY'
import json
from pathlib import Path
report = json.loads(Path("image1.json").read_text())
report["coverage"]["lto_gaps"] = -1
Path("invalid.json").write_text(json.dumps(report))
PY
bst-sbom --report sample invalid.json --file /usr/share/codec.dat --json > result.json
```

| Modified field, set to −1 | P24 result |
| --- | --- |
| `unresolved` or `unmatched_members` | Exit 2 |
| `ambiguous_outputs` | Recomputed as 0 for this fixture |
| `lto_gaps` or `script_gaps` | Exit 0, negative value copied into the search result |

The last result fails `report_schema("bst-sbom")` under Draft 2020-12.
[Baseline validation](src/bst_tools/tree/sbom_diff.py) checks some counts.
[Search](src/bst_tools/tree/sbom_search.py) recomputes transformation
ambiguity and passes the remaining coverage through. Validate nested rows
and counters before use, including positive but inconsistent counts. Keep
early v1 reports with absent optional fields readable. A checked inventory
digest covers neither the link evidence nor the report as a whole.

### A8. Contract and input limits vary by consumer

**Correctness and resource use, P25 and P31.** [API v1](src/bst_tools/tree/api.py)
exposes 28 command/version schema entries for 25 executables. Of the other
seven, browse and review are interactive. CAS, diff, ELF, blame and grep
produce machine-readable data outside this registry. Index queries and
project searches even differ in framing under `bst-cas find`. Preserve
that distinction in a new contract registry keyed by command, mode,
version and framing.

Snapshot storage rejects non-finite numbers and bounds expansion. Maps and
saved SBOMs have a 64 MiB per-input cap. [Review](src/bst_tools/tree/review_bindings.py)
reads a whole report into text. [History](src/bst_tools/tree/build_history.py),
[saved plans](src/bst_tools/tree/plan_cli.py), [size baselines](src/bst_tools/tree/lint_metrics.py)
and [loader profiles](src/bst_tools/elf/resolve.py) use separate JSON readers.
Share byte accounting, duplicate-key and finite-number checks. Keep semantic
validation per format and preserve streaming for journals and JSON Lines.
The base wheel should still work without a schema library.

### A9. Report attachment does not establish provenance

**Attribution, P27 and P32.** Generated `bst-diff image1.tar image3.tar
--archives --json` and passed the saved report to
[attachments](src/bst_tools/tree/review_bindings.py) under an unrelated
but selectable element. It was accepted. Both archive providers lacked
element, key and tree. This is a legal manual association today. Treat it
as a user assertion. Check any supplied identities against both revisions,
reject contradictions and display the verification state.

[Provider](src/bst_tools/artifacts.py) identifies a backend, element, key
and files tree. [Capture](src/bst_tools/tree/adapter.py) can add a literal
project name alongside version, options and strictness. Neither establishes
a source repository, immutable revision, publication or downstream import.
A content-addressed tree can have many owners. Its executable bits and
links also cannot reproduce full tar mode, UID and GID metadata. A release
record needs typed identities for each stage.

### A10. Cross-image lookup stops at the boundary of each image

**Primary feature gap, P27–P30.** [Selection](src/bst_tools/tree/sbom.py)
walks backwards from shipped paths through digest, member, transform and
root-scoped requirement edges. [Multi-image search](src/bst_tools/tree/sbom_search.py)
applies this independently. In the fixture image3 contains image2, which
contains image1. Searching for image1's tar digest finds image2 alone.
Searching for the payload also finds a loose copy in image3. Neither query
returns the two-hop path. Repacking only timestamps changed the tar digest
and preserved the inventory digest.

Keep local resolution isolated. Add an explicit cross-output edge only
when a byte comparison, declared import or packaging record warrants that
specific relation. A global pool of library names or file digests would
silently transfer evidence between incompatible roots and producers.
The [SBOM guide](docs/sbom.md) gives expected answers and counterexamples.

### A11. Observation has no general output binding

**Attribution and diagnostics, P26 and P30.** The private [worker](src/bst_tools/tree/trace_backend.py)
is pinned to BuildStream 2.8.2 on Linux. It records staged paths, selected
successful operations, build status and available output tree identities.
Requests can be batched. There is no general copy ledger or output byte
history. [SBOM trace matching](src/bst_tools/tree/sbom.py) accepts one
link, filters archive opens by path and consumer, and keeps the supplied
archive binding separate. The [SPDX projection](src/bst_tools/tree/sbom_spdx.py)
exports files and resolved dependencies, losing build investigation detail.

A recorded access can belong to a generator or a failed build. A cached
build may produce no new observations. Preserve attempt boundaries, stage
overlaps and missing coverage. Start with explicit packaging manifests
from producers. Add optional trace correlation only when inputs, actions
and output digests can be bound. Keep raw arguments and environment out of
portable records.

### A12. Repeated searches redo work and expanded archives need budgets

**Scale, P28 and P31.** A local warm-file probe used a generated 2,000-file
tar, decimal index bytes per file and a 480,435-byte indented native report.
Called `search` with one provider digest and a generator invoking
`read_report` for the same file under distinct names. Each image returned
one match. The table gives the median of three calls, excluding process startup and output.

| Report labels | 1 | 10 | 25 |
| --- | ---: | ---: | ---: |
| Elapsed milliseconds | 46 | 386 | 806 |

These numbers illustrate repeated validation and traversal on one machine.
They do not predict production throughput. [Archive scanning](src/bst_tools/core/archive.py)
streams file contents but retains member metadata. [CAS](src/bst_tools/cas/index.py)
already bounds directory depth and entry count. Introduce cumulative byte,
member, depth and result budgets before recursive ingestion. Prefer a
rebuildable reverse index over immutable reports. Keep it separate from the
machine-local CAS index and test indexed results against direct traversal.

### A13. The suite import check misses a CAS cycle

**Resolved in P33.** The original check covered only the tree commands.
It missed the import of `cas.index` by `cas.batch` together with the lazy
import of `cas.batch` in `index.load_artifact`. Both modules now use
[cas.digest](src/bst_tools/cas/digest.py). The single-artifact entry point
still delegates to the checked batch implementation and
`cas.index.digest_parts` remains available.

The [static check](tests/tree/test_imports.py) walks all Python modules
under `src`, including `bst_tree.api`, conditional imports and imports in
functions. A regression test restores the old edge in memory and checks
that it creates a cycle. [Service tests](tests/core/test_boundaries.py)
limit cross-application imports to named symbols and keep optional CAS
access and alias dispatch local to their callers.

The [public API](src/bst_tools/tree/api.py) and commands import the same
[graph queries](src/bst_tools/tree/graph_query.py),
[policy checks](src/bst_tools/tree/lint_checks.py),
[optimization](src/bst_tools/tree/optimization.py) and
[cache calculations](src/bst_tools/tree/cache_analysis.py).
[Review analysis](src/bst_tools/tree/review_analysis.py) handles plan
differences, cache selection and root lookup without Textual. The screens
own keyboard handling, filtering controls and presentation.

Release capture uses the shared archive scanner and
[native report builder](src/bst_tools/tree/sbom_report.py). Release replay
can follow imports and assembly records without loading the local CAS,
SQLite, a network client, a command runner or a UI. Callers can still
supply an [optional offline search index](docs/sbom-index.md).

## Proposed boundaries

| Component | Owns | Must remain independent of |
| --- | --- | --- |
| Existing graph and evidence producers | Graphs, CAS reads, trace attempts, ELF contexts, link evidence, native inventories | Other repositories' execution environments |
| Shared report readers | Format selection, bounded decoding, structural and semantic validation, diagnostics | Network, UI, release policy |
| Release records and offline queries | Immutable occurrences, typed relationships, coverage, witnesses and reverse traversal | BuildStream internals, local CAS layout, Git hosting credentials |
| Optional index | Derived postings and cached validation by report digest and reader version | Authority over producer identity or missing reports |
| CLI, review and CI | Explain results and enforce explicit policies | Independent implementations of graph traversal or provenance rules |

See the [roadmap](roadmap.md) for dependencies and acceptance tests. The
following review is retained for its original reproductions and links.

## Historical review after P14

Reviewed on 2026-12-28 at [4e52461](https://github.com/Mephistophiles/buildstream/tree/4e524613094d612ee8e3859f2f59ad78fa7a9bff/contrib/bst-tree).
The [roadmap](roadmap.md) tracks proposed changes. The first correctness fix
is saved-plan validation. The largest gap in what we can explain is the step
between declaring an input and shipping bytes from it.

### P21 packaging update

The findings below describe the P14 baseline. The [current layout](docs/core.md#package-layout)
puts seven domains in one wheel and preserves `bst_tree.api` as a compatibility
module. Shared code lives in `bst_tools.core`. The [boundary tests](tests/core/test_boundaries.py)
check relative and absolute imports against the new source directories.

### What to preserve

| Boundary | Current responsibility | Invariant |
| --- | --- | --- |
| [Capture](src/bst_tools/tree/adapter.py) and [storage](src/bst_tools/tree/storage.py) | Live BuildStream queries, JSON, gzip and packed snapshots | Offline analysis can run without a project. A packed graph query can skip input history. |
| [Graph](src/bst_tools/tree/model.py) and [traversal](src/bst_tools/tree/traversal.py) | Declarations, target selection and role-aware paths | A build path takes one build edge followed by runtime edges. A dual declaration can participate in both roles. |
| [KeyGraph](src/bst_tools/tree/keygraph.py), [costs](src/bst_tools/tree/costs.py) and [planning](src/bst_tools/tree/plan.py) | Key inputs, cost propagation and scheduled tasks | Runtime components can be cyclic. A cost calculation that needs a topological order may reject cycles. A predicted job is distinct from a reachable element. |
| [Impact](src/bst_tools/tree/impact.py) and [optimization](src/bst_tools/tree/optimize.py) | Simulations and candidate edits | Preserve the original snapshot and YAML. State the target, role and assumptions behind each estimate. |
| [Public API](API.md), [command contracts](tests/tree/test_contracts.py) and the TUIs | Headless Python calls, versioned JSON and interactive views | Keep 24 standalone entry points, 22 JSON producers, API v1 and snapshot formats 1–3. Keep Textual optional. |

The [suite boundary](docs/core.md) matters for future work.
Keep graph reasoning here. Exchange versioned reports with ownership and ELF
tools. Share generic subprocess support through `bst-tools-core` and use the
optional CAS index for inventory. Keep the removed dispatcher out of this path.

### Findings

#### A1. A successful comparison can produce invalid JSON · P15

[`saved_plan`](src/bst_tools/tree/plan_cli.py) checks action groups, membership and
completeness. `run` attaches `actual` to that same input document. Required
fields outside those checks can disappear from the output.
I replayed [the fixture log](tests/tree/contracts/build.log) against a generated
plan, changing one field at a time.

| Saved input | Exit with `--check` | `actual.consistent` | [Plan v1 schema](src/bst_tools/tree/report-schemas.json) |
| --- | --- | --- | --- |
| Original | 0 | true | Valid |
| Omit `targets` | 0 | true | Invalid |
| Omit `elements["app.bst"].state` | 0 | true | Invalid |
| Omit `elements["app.bst"].key` | 0 | true | Invalid |

The last case exercises documented name-only comparison for older plans.
Normalize that missing key to `null`. Reject malformed required structure
before comparison. Keep schema validation in contract tests so the base wheel
can stay lightweight.

Reproduce from `contrib/bst-tools` with the installed commands and test extra.
The last line raises a validation error on the reviewed revision.

```sh
cd tests/tree/contracts
python3 - <<'PY'
import json
import subprocess
import tempfile
from pathlib import Path
from jsonschema import Draft202012Validator
from bst_tree.api import report_schema

def plan(*args):
    return json.loads(subprocess.check_output(["bst-plan", *args, "--format", "json"]))

with tempfile.TemporaryDirectory() as tmp:
    path = Path(tmp) / "plan.json"
    saved = plan("--snapshot", "after.json")
    del saved["targets"]
    path.write_text(json.dumps(saved), encoding="utf-8")
    result = plan("--from-plan", str(path), "--actual", "build.log", "--check")
    Draft202012Validator(report_schema("bst-plan")).validate(result)
PY
```

#### A2. Different consumers assume different build contexts · P15

With two copies of [after.json](tests/tree/contracts/after.json) differing only in
`metadata.options.arch` (`x86_64` and `aarch64`), `api.lint` with the default
policy and a baseline returned `failed=False`. [Trends](src/bst_tools/tree/trends.py)
rejected the same pair via `api.trends`. [Paired runs](src/bst_tools/tree/build_log.py) also require
strict snapshots and compare options and BuildStream version.
[History v1](src/bst_tools/tree/build_history.py) retains element names and timing
data only. Pooling two architectures can silently change the median.

Cross-configuration comparisons are useful. Give CI a shared, opt-in check
that distinguishes matching, conflicting and missing evidence. Keep historical
name-only samples identifiable. Record the actual artifact digest separately
from its predicted key and any log prefix.

#### A3. The graph stops at declared inputs · P16–P18

[Build log events](src/bst_tools/tree/build_log.py) recognize scheduler outcomes.
[Input provenance](src/bst_tools/tree/provenance.py) explains configuration and YAML
origins. [Size reports](src/bst_tools/tree/size.py) count files in selected artifacts.
None of these establish which staged headers were read, which archive members
the linker selected or which files reached an integrated image.

[`Element._stage_artifact`](../../src/buildstream/element.py) has the staging
result, filters and overlap context. [`BuildElement`](../../src/buildstream/buildelement.py)
runs shell commands in batches. [`_SandboxREAPIBatch`](../../src/buildstream/sandbox/_sandboxreapi.py)
can combine several commands in one script. A hook on `Sandbox.run` alone
misses nested tools. A client can also submit a [remote action](../../src/buildstream/sandbox/_sandboxremote.py)
that returns a cached result. See the [trace design](BUILD_TRACE.md) for the
proposed experiment, evidence model and limits. No executor tracing was tested
as part of this review.

#### A4. Two dependency cycles cross responsibilities · P19

The 48 package modules have 161 distinct direct relative import pairs at
module level and 179 including nested imports. The first graph is acyclic.
The second has two nontrivial strongly connected components.

| Cycle or coupling | Cause | Proposed cut |
| --- | --- | --- |
| `plan` ↔ `build_timing` | `plan.run` imports timing locally. Timing imports `plan` and `requirements`. | Put CLI selection and rendering above both analyses, following [impact_cli](src/bst_tools/tree/impact_cli.py). |
| `model` ↔ `provenance` | `Graph._from_dict` loads the v3 validator. The validator imports `same_value`. | Extract type-preserving JSON equality to a leaf module. Keep v3 validation mandatory on full loads. |
| `optimize` → `lint`, `impact` → `semantic` | Alternative paths and role constants live in feature modules. | Move shared graph primitives next to traversal. Keep policy and presentation with their respective callers. |

Counted `ast.ImportFrom` with a nonzero level in `src/bst_tools/tree/*.py`,
deduplicating source/destination pairs, resolving `from . import name`
and comparing `Module.body` with `ast.walk`. Importing `bst_tree.api` in
a fresh interpreter loaded 27 package submodules including the facade.
This measures coupling. It does not measure startup latency.

##### P19 follow-up

[Planning](src/bst_tools/tree/plan.py) computes the task graph and schedule.
[Timing](src/bst_tools/tree/build_timing.py) uses those calculations.
[The CLI](src/bst_tools/tree/plan_cli.py) selects live, saved or logged input,
calls the [saved-plan validator](src/bst_tools/tree/plan_validation.py) when
needed and delegates text output to [plan_render](src/bst_tools/tree/plan_render.py).
History collection also has a [separate entry point](src/bst_tools/tree/build_history_cli.py)
so that estimating durations does not import the CLI or project adapter.

The model calls the provenance validator on full v3 loads. Both provenance
and comparison code use [typed JSON equality](src/bst_tools/tree/json_values.py).
Choosing a live provenance executable belongs to the project adapter.
[Traversal](src/bst_tools/tree/traversal.py) owns alternative paths, roles and scopes.

The [import tests](tests/tree/test_imports.py) walk the Python syntax tree,
including local imports, and check the whole package for cycles. They also
check transitive dependencies of the analysis modules. The P18 tree had two
cycles across 64 modules. The P19 tree has none across 69 modules, counting
the package initializer. Dynamic imports by string are outside this check.

#### A5. Repeated graph work in review and optimization · P20

Constructing [ReviewApp](src/bst_tools/tree/review_tui.py) with two copies of
`after.json` and changing the new `lib.bst` and `app.bst` keys to 64 `d`
and 64 `e` characters respectively invoked `KeyGraph.__init__` four times.
[SemanticDiff](src/bst_tools/tree/semantic.py) builds two indexes without consumers.
[Key explanation](src/bst_tools/tree/explain.py) builds two with consumers for
this strict pair. [Switching pairs](src/bst_tools/tree/review_cache.py) uses the
same combination. The [combined benchmark](benchmarks/graphs.py) hosts a
semantic screen in isolation. It misses this construction cost.

For each row below, replace the fixture dependencies with N leaves copied
from `lib.bst`, each with a single incoming build edge from `app.bst`.
Clear `cache_state` and count `Graph.adjacency` calls during
`api.optimize(graph, suggest_build="app.bst", limit=...)`.

| Direct build inputs | `limit=10` | `limit=None` |
| ---: | ---: | ---: |
| 100 | 35 | 305 |
| 500 | 35 | 1,505 |
| 1,000 | 35 | 3,005 |

Each call allocates lists and sorts edges. The counts describe this graph
shape only. Each simulation changes the graph, so a global cache would risk
stale answers. Share immutable indexes within a comparison and use a separate
view for each edit. Keep full replay as a correctness oracle. Profile
`size_report` separately on chains, where it computes closure per element.

**P20 follow-up.** Review now shares one key index per side of a strict
comparison. For build suggestions two passes label dependencies reached
exclusively through one direct build input, first for staging and then
for all selected targets. Timed and explained queries overlay the affected
row. The batch still gets a complete simulation. See the [measurements](benchmarks/README.md#review-suggestions-and-size)
and [regression tests](tests/tree/test_resources.py).

#### A6. Snapshot reads have no shared byte budget · P20

[`load_data` and `_unpack`](src/bst_tools/tree/storage.py) validate formats and
section names. JSON and gzip decode complete documents. Packed reads can
load whole sections, read arbitrarily long provenance records and spool
non-seekable input to disk. Live subprocess limits do not bound these
operations. Add explicit budgets and cleanup tests before reusing this
path for large evidence files. Keep trace records independently streamable.

**P20 follow-up.** [Snapshot read limits](README.md#snapshot-read-limits)
now cover expanded JSON, the sum of selected ZIP members, individual
provenance records and temporary disk usage for packed streams. The reader
closes the spool on errors and cancellation. Trace replay keeps its separate
stream and record limits.

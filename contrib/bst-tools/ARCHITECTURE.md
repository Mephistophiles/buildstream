# Architecture review of bst-tools after P63

Reviewed 2026-12-31 at [3441bd0](https://github.com/Mephistophiles/buildstream/tree/3441bd0f49f9b4329ec02e2592aa18114a53cd66/contrib/bst-tools).
[Roadmap P64–P73](roadmap.md#next-stages) · [P53 audit](#architecture-review-of-bst-tools-after-p53)

**Start with the evidence used by CI.** A size report can carry the right
snapshot key and the wrong archive. Next, separate files newly referenced
by one package from files newly seen across an entire cache sample. A
later rebuild can coincide with package growth even when the sampled
file set never grew. Both findings affect decisions on large builds.

Keep the standalone commands, single wheel and offline readers. Put
identity checks where measurements enter the suite. Keep graph traversal,
file ownership and scheduler evidence in their existing modules. Share
validated records with the terminal views. There is no need for a
long-running service or a common database for unrelated projects.

## Investigating a large rebuild with P63

Use [ordered private observations](docs/cas.md#private-observation-format)
from one worker and cache scope. With three consecutive samples, run

```sh
bst-cas turnover 01.jsonl 02.jsonl 03.jsonl --sort present --top 20
bst-cas turnover 01.jsonl 02.jsonl 03.jsonl --sort incoming --all --json
```

First check sample gaps. `present` counts observations containing the
package. It cannot count cache hits or distinguish a pull from a build.
Compare the package's `deltas` with the same interval's global `delta`.
An increase for LLVM with zero global arrivals is the case in [A41](#a41).
If other keys disappeared, use [a pressure manifest](docs/cas.md#relate-growth-to-later-build-time)
to check which later jobs actually rebuilt those keys. Sum the distinct
jobs once. Keep quota and cleanup records for any causal investigation.

## Scope and method after P63

[Package metadata](pyproject.toml) declares 33 scripts in 24 entry modules.
Using the [static import collector](tests/tree/test_imports.py), intersecting
each module's imports with the discovered module names gives 168 modules
and 597 internal edges under `bst_tools`, or 170 and 598 with `bst_tree`.
The graph remains acyclic. Conditional imports count. From the 33 entry
points, 32 can reach `core.scope`, 27 `tree.model`, 26 `core.process`, 12
`artifacts`, nine `tree.trace` and four `tree.usage`. These counts measure
static dependencies. Runtime imports depend on the chosen operation.

| Commands | Boundary reviewed | Decision |
| --- | --- | --- |
| `bst-snapshot`, `bst-inputs`, `bst-origin`, `bst-browse`, `bst-source-files`, `bst-artifact-files` | [Project inspection](src/bst_tools/tree/inspection.py), resolved fields, workspace and artifact previews | Keep mutable workspace observations distinct from snapshots. Check the artifact identity across listing and preview in [A43](#a43). |
| `bst-print`, `bst-path`, `bst-paths`, `bst-chains`, `bst-why`, `bst-rdeps`, `bst-rebuild-select` | [Queries](src/bst_tools/tree/graph_query.py), [scope](src/bst_tools/core/scope.py) and reverse paths | Preserve the build first hop and subsequent runtime phase. Separate simple-chain enumeration from shortest paths in [A47](#a47) and [A48](#a48). |
| `bst-graph-diff`, `bst-closure-diff`, `bst-key-explain`, `bst-review` | [Semantic changes](src/bst_tools/tree/semantic.py), key evidence and [review series](src/bst_tools/tree/review_analysis.py) | Keep declared edge changes, role changes and retained routes separate. Reuse the same pressure and release evidence in interactive review. |
| `bst-plan`, `bst-build-history`, `bst-cache-audit`, `bst-cas` | Scheduler events, context, private observations and [turnover](src/bst_tools/cas/turnover.py) | Distinguish measured job time, estimates, package membership and global arrivals in [A41](#a41), [A42](#a42) and [A44](#a44). |
| `bst-doctor`, `bst-trace`, `bst-usage`, `bst-impact`, `bst-optimize`, `bst-lint` | [Recorder](src/bst_tools/tree/trace_backend.py), replay, provider status and baseline policies | Keep explicit uncertainty and positive witnesses. Check imported measurements and avoid expanding every route in summary mode in [A40](#a40) and [A46](#a46). |
| `bst-du`, `bst-blame`, `bst-grep`, `bst-elf`, `bst-diff`, `bst-sbom` | [Providers](src/bst_tools/artifacts.py), content comparison, archive and release evidence | Preserve path multiplicity, full-file identity and declared release slots. Reuse observations and bound trace and file work in [A42](#a42), [A45](#a45) and [A49](#a49). |

The [base wheel smoke test](tests/core/headless_smoke.py) exercised help
and version for all scripts without optional packages. The [release
exercise](tests/core/release_workflow.py) passed for three repositories,
including direct and indexed queries. The isolated Linux CPython
3.12.16 suite passed 1,578 tests and skipped 22 requiring optional tools,
live BuildStream or the fork-specific provenance backend.
The measurements below use disposable files, generated graphs and
synthetic observations. They do not measure a production worker, LLVM
build time, physical storage consumption or the cause of a removal.
The Yama control was unavailable here. [P45](roadmap.md#p45) remains open.

## Findings after P63

<a id="a40"></a>

### A40. A snapshot key can accompany the wrong size measurement

**Addressed · [P64](roadmap.md#p64).** Two strict snapshots of `app.bst`
shared project, options, engine and plugin context. Full keys differed.
With a five-byte file before and a twenty-byte file after, a zero-growth
`bst-lint --strict-context` rule exited 1. Reusing the first tar by mistake
in the second `bst-du --snapshot ... --archive app.bst ...` invocation
produced the new key, a five-byte result and lint exit 0. No report edit
was needed. [Archive ownership is supplied by the caller](README.md#artifact-and-closure-sizes).
[Size rows](src/bst_tools/tree/size.py) take the graph key. An archive
scan alone cannot establish which build produced the measured files.

The audit also found a separate validation gap. In the [baseline fixture](tests/tree/test_lint_baseline.py)
`examples`, the total grew from 100 to 112 bytes. Changing just the first
row's `own.file_bytes` from 50 to zero made the same one-byte growth
budget pass at 62 bytes. The known count and total still contradicted it.
[read_sizes](src/bst_tools/tree/lint_metrics.py) also accepted nonempty
coverage errors and missing names alongside `complete=true`. Internal
consistency checks and independent evidence of origin solve different problems.

P64 adds [measurement validation](src/bst_tools/tree/size_evidence.py)
and [offline exports](src/bst_tools/tree/size_export.py). Consistency
checks apply to every imported runtime report. To reject unbound archives
enable [`require-bound`](README.md#growth-budgets). Trust the producer of
the manifest and reports. The [regression tests](tests/tree/test_size_evidence.py)
exercise a swapped tar with the same archive length and a different digest.

<a id="a41"></a>

### A41. Package growth can consist entirely of already present files

**Addressed · [P65](roadmap.md#p65).** In the [pressure fixture](tests/tree/test_cache_pressure.py),
repeat `series` with a stable package owning the five ten-byte blobs
`sabcx` in every capture. The LLVM and Clang rows each gained 20 bytes in
the second interval. All four global `added_bytes` values were zero.
The later 17-second library rebuild appeared alongside both growers and
once in the summary. That is correct for the [documented correlation](docs/cas.md#relate-growth-to-later-build-time).
The original ranking could not separate these transfers from new content.

P65 joins arrivals to the previous global digest union in
[turnover](src/bst_tools/cas/turnover.py). The new endpoint supplies
the owner count before display filters. [Audit and review](docs/cas.md#read-the-evidence)
keep the original net-growth correlation and separately rank arrivals
including equal-size replacements. A digest new to two packages appears
in both shared columns and once globally. Unreferenced blobs, other cache scopes,
compression, quota enforcement and events between samples remain unknown.

<a id="a42"></a>

### A42. A recorded key-to-tree change disappears from turnover

**Addressed · [P66](roadmap.md#p66).** Two sealed observations from
`capture` in the same fixture used one alias, one strong key and two
different files roots with identical file membership (`ab` then `ba`).
Turnover showed 20 bytes retained, one distinct key and no file, ref
or key arrivals or losses. The root change was invisible. Real examples
can include renamed files or changed executable bits.

P66 keeps adjacent ref sets in temporary SQLite and reuses the
[inventory comparison](src/bst_tools/cas/bindings.py) per package.
[Turnover](docs/cas.md#investigate-a-changed-tree) now ranks these
changes independently of file arrivals. The [release selector](src/bst_tools/tree/release_binding.py)
reads either private format through one [CAS service](src/bst_tools/cas/observation.py).
It validates the entire capture before opening the release index and
retains the observation ID in private review evidence. The
[three-repository test](tests/tree/test_release_variant.py) checks the
same capture against direct, cold-index and warm-index results.

<a id="a43"></a>

### A43. Two artifact listings can silently describe different paths

**Reproduced with a scripted runner · [P67](roadmap.md#p67).**
[ProjectInspector.load](src/bst_tools/tree/inspection.py) reads a long
listing and a plain listing separately. Returning one directory named
`old` and then one path named `new` yielded an entry named `new` with the
details for `old` and `directory=True`. Only the lengths were compared.
The preview cache uses the element name. A pull explicitly clears it,
but another writer can also replace the artifact. Both the
[CLI](src/bst_tools/tree/headless_inspection.py) and browser use this reader.

<a id="a44"></a>

### A44. Scheduler agreement and forecast validity are independent

**Reproduced · [P68](roadmap.md#p68).** Create the three-element
[cache audit project](tests/tree/test_cache_audit.py), give each build
one second of history and supply matching successful jobs. Alter the
saved estimate to 99 covered of one selected, zero serial seconds and
120 scheduled seconds. `bst-plan --from-plan ... --actual ... --check --json`
returned 0 and re-emitted the estimate. `actual.consistent` correctly
described those jobs. The [plan reader](src/bst_tools/tree/plan_validation.py)
checked individual field types without reconciling the sample counts,
element set or duration relationships. A consumer could trust an
impossible forecast alongside a valid comparison.

<a id="a45"></a>

### A45. The SBOM archive witness cannot replay a large accepted trace

**Reproduced · [P69](roadmap.md#p69).** Use the [SBOM link fixture](tests/tree/test_sbom.py)
with one map, archive, strip transform and `--consumer app.bst`. The
small `usage-tool.jsonl` succeeded. The [P61 journal](tests/tree/test_trace_budgets.py)
of 67,259,532 bytes failed at line 1,122 with the 64 MiB limit. The
same `--max-bytes 75497472` accepted by `bst-usage` was rejected by
`bst-sbom` as an unknown option. The [inventory reader](src/bst_tools/tree/sbom_report.py)
also retains the consumer's actions and inputs before filtering for
archive opens. The [release journal](src/bst_tools/tree/release_journal.py)
has a different evidence contract. Keep those limits independent.

<a id="a46"></a>

### A46. A compact usage summary still expands every provider-to-root pair

**Measured · [P70](roadmap.md#p70).** One consumer has N direct build
inputs, all reaching the first of N libraries in a runtime chain.
Stage a distinct path for each of the 2N providers, then open only
the final library. Count the lengths returned by `members` in
[usage._routes](src/bst_tools/tree/usage.py) during `summarize`.
Start `tracemalloc` after constructing the graph and journal.

| N | Expanded root names | Direct statuses | Peak traced bytes |
| ---: | ---: | ---: | ---: |
| 100 | 10,100 | 100 | 301,196 |
| 250 | 62,750 | 250 | 1,028,030 |
| 500 | 250,500 | 500 | 3,054,575 |
| 1,000 | 1,001,000 | 1,000 | 10,673,314 |

The largest journal was 322,242 bytes. The summary needs direct
statuses only. The detailed report may legitimately list all roots.
Propagate observed and uncertain runtime evidence separately, keeping
the ordering of direct observations, runtime supply and gaps.

<a id="a47"></a>

### A47. The chain count limit does not bound unsuccessful search

**Measured · [P71](roadmap.md#p71).** In all scope, connect `start` to
two nodes in the first layer and to `z`. Connect each pair to both nodes
in the next layer. Return both final nodes to `start`. Sort the layer
names before `z`. Reverse reachability includes all layers, yet none can
reach `z` on a simple path without revisiting `start`. With `--max-chains 1`,
[enumeration](src/bst_tools/tree/graph_query.py) returned just the direct
edge and `truncated=false` every time. For 8, 12 and 16 layers it read
forward adjacency 511, 8,191 and 131,071 times. The largest graph has
only 34 nodes. Keep a separate bound for search effort.

<a id="a48"></a>

### A48. Many roots repeat the same failed path search

**Measured · [P72](roadmap.md#p72).** Use the shared chain from
[A39](#a39). Add one extra root with a direct build edge to a separate
destination. Count forward adjacency reads after constructing the build
view. Only one root reaches the destination. [Graph.paths_to](src/bst_tools/tree/model.py)
and [explain_why](src/bst_tools/tree/graph_why.py) still walk the whole
shared chain for every unsuccessful root.

| Other roots | Path visits | Why visits | Paths found |
| ---: | ---: | ---: | ---: |
| 250 | 62,751 | 62,752 | 1 |
| 500 | 250,501 | 250,502 | 1 |
| 1,000 | 1,001,001 | 1,001,002 | 1 |

Reuse destination pruning from [impact](src/bst_tools/tree/impact.py)
where it preserves the query's phase and tie rules. `why` also needs
every valid introducer. A single shortest-path predecessor cannot supply that.

<a id="a49"></a>

### A49. Artifact comparison repeats verified opens for aliases

**Measured · [P73](roadmap.md#p73).** Create a [local CAS fixture](tests/cas/conftest.py)
with N file paths sharing the same three-byte blob. Compare the tree
with itself using [ArtifactComparison](src/bst_tools/diff/artifacts.py)
in CAS tree mode. For 100, 500 and 1,000 paths, both cold and warm runs
recorded one file presence probe and 200, 1,000 and 2,000 file reads.
There were no changed paths. The [index](src/bst_tools/cas/index.py)
counts verified opens even when a cached signature avoids rehashing.
These are not counts of full checksum passes. The extra opens classify
the same four-byte ELF prefix for each path and side. Preserve content
verification, file identity and every path when reusing results.

---

# Architecture review of bst-tools after P53

Reviewed 2026-12-30 at [b0d6958](https://github.com/Mephistophiles/buildstream/tree/b0d6958ceebf9c5f9699afc0d174d57363249434/contrib/bst-tools).
[Roadmap P54–P63](roadmap.md#after-p53) · [P44 audit](#architecture-review-of-bst-tools-after-p44)

**[P54](roadmap.md#p54) through [P63](roadmap.md#p63) are complete.**
CI checks each successful job. The explorer checks for changes to refs
during a scan and can associate strong keys with tree pairs across scans.
Shared file probes are scoped to one metadata root or artifact batch.
Private observations support offline turnover across multiple captures.
The [pressure manifest](docs/cas.md#relate-growth-to-later-build-time) binds
those observations to specific jobs in cache audit and offline review.

**Keep the single wheel, standalone commands and offline API.** Use a
portable inventory to connect local measurements with offline analysis. Let
`bst-cas` measure storage, `bst-cache-audit` match work to observations
and `bst-sbom` follow declared outputs into releases. They can exchange
versioned data without sharing a live database or requiring BuildStream
on the analysis host.

## What we can tell about cache pressure today

Use the [current explorer](docs/cas.md#explore-retained-packages) during
quiet intervals on one worker. Capture the strict graph with cache state
before each build and keep its corresponding scheduler log.

```sh
bst-cas explore --inventory before.jsonl
# Capture pre.json, run the build and keep its main log in build.log.
bst-cas explore --compare before.jsonl --inventory after.jsonl --all --json > after.json
bst-cache-audit --run pre.json build.log --all
```

Check the exit code and `complete` before using `after.jsonl` as the
next baseline. Inspect `comparison.changes` in `after.json`. Every invocation
of `explore --compare` scans the live cache again. Pass repeated
`--run SNAPSHOT LOG` pairs oldest first to investigate repeated work.

| Question | Current evidence | Remaining gap |
| --- | --- | --- |
| Which package retains many versions? | Explorer ranks distinct strong keys, tree combinations and file bytes. | Use a private inventory for key-to-tree associations. An aggregate report cannot recover them. |
| Which build consumed time again? | Cache audit ranks repeated successful jobs by element and key, with separate prefix evidence. | A package building a succession of different keys can be expensive with zero repeated keys. |
| Which other packages lost data? | Offline turnover reports gross file arrivals and losses per package and across the cache. | A ref loss can leave all its blobs shared. Events between captures are unknown. |
| Did rebuilding LLVM evict another package? | A build log and nearby scans can establish timing and co-occurrence. | Establishing the cause requires independent removal or quota evidence. Manual cleanup and another writer can produce the same observations. |

## Coverage and checks

The [package](pyproject.toml) exposes 33 scripts in 24 entry modules.
The [base wheel check](tests/core/headless_smoke.py) passed, including
help and version for every script. The [import collector](tests/tree/test_imports.py)
found 160 modules and 551 internal edges under `bst_tools`, or 162 and
552 including `bst_tree`. Topological sorting succeeds. Counting scripts
whose imports can reach a module gives 32 for `core.scope`, 25 for
`core.project`, 12 for `artifacts`, nine for `tree.trace` and four for
`tree.usage`. These counts include conditional imports.

| Commands reviewed | Decision |
| --- | --- |
| `bst-snapshot`, `bst-print`, `bst-browse`, `bst-origin`, `bst-inputs` | Keep snapshots portable. Preserve source, workspace and junction context when associating a key with work. |
| `bst-path`, `bst-paths`, `bst-chains`, `bst-rdeps`, `bst-why`, `bst-impact`, `bst-rebuild-select` | Retain P44 and P53 phase rules. Keep independent chain enumeration and cycle semantics. P61 covers trace-driven suggestions. |
| `bst-graph-diff`, `bst-closure-diff`, `bst-key-explain`, `bst-review` | Use existing graph comparisons for changed inputs. Keep the release review and CLI on one evidence model. |
| `bst-plan`, `bst-cache-audit`, `bst-build-history`, `bst-optimize` | Resolve inconsistent job evidence before joining it to cache intervals. Keep timing forecasts separate from observed job durations. |
| `bst-doctor`, `bst-trace`, `bst-usage`, `bst-lint` | Preserve private recorder selection and failure diagnostics. Make large-trace decisions reproducible. P45 still needs a scope 2 worker. |
| `bst-cas`, `bst-du`, `bst-artifact-files`, `bst-source-files` | Distinguish retained CAS content from logical closure sizes. Limit repeated presence checks and closure storage. |
| `bst-blame`, `bst-grep`, `bst-elf`, `bst-diff`, `bst-sbom` | Keep artifact access centralized. Bound streaming diagnostics and connect exact release declarations to private cache observations. |

The full suite ran in an isolated Linux CPython 3.12.16 environment.
It passed 1,438 tests and skipped 21 requiring optional tools, live
BuildStream integrations or the fork-specific provenance backend.
The [three-repository exercise](tests/core/release_workflow.py) passed
with direct queries, a cold index and a warm index. All new measurements
below use synthetic inputs. No production cache, LLVM build or eviction
event was observed. This environment lacks the Yama scope control, so
[P45](roadmap.md#p45) stays open.

## Findings after P53

<a id="a30"></a>

### A30. A successful build masks other scheduler evidence

**Resolved in [P54](roadmap.md#p54).** The [regression matrix](tests/tree/test_scheduler.py)
uses one buildable `app.bst`, full snapshot key A, matching strict context
and a successful session. The table shows exit codes before and after the
fix. Both plan modes and cache audit use `--check`. History uses `--snapshot`.

| Scheduler events | Plan actual | Plan run | Cache audit | History |
| --- | ---: | ---: | ---: | ---: |
| Matching build | 0 | 0 | 0 | 0 |
| Pull of key B, then build of A | 0 → 1 | 1 | 1 | 0 → 2 |
| Build with `????????` key | 0 → 1 | 1 | 1 | 2 |
| Build with blank key | 0 → 1 | 0 → 1 | 1 | 2 |
| Skipped pull followed by matching build | 0 | 0 | 0 | 0 |
| Two matching builds | 1 | 1 | 1 | 0 |

[The shared reader](src/bst_tools/tree/build_log.py) checks all successes
and rejects duplicate input logs by file identity. Plan comparison retains
the last successful build for display. Timing and cache audit resolve
prefix collisions across the selected series. Timing excludes incomplete
runs before forecasting. Cache audit keeps each observation for repeat
analysis. History checks scoped keys and preserves each successful local
build, including repeated measurements in distinct files. Merged history
contains no source file identities.

### Reproducing the CAS measurements

With the CAS extra installed, run this from the repository root.
The [driver](benchmarks/cas_explore.py) writes only temporary synthetic
objects, metadata and a derived index. It prints one JSON record per case.

```sh
python3 contrib/bst-tools/benchmarks/cas_explore.py
```

<a id="a31"></a>

### A31. A replaced ref can leave a scan apparently complete

**Resolved in [P55](roadmap.md#p55).** The driver atomically replaces
one ref immediately after its old files tree has been read. Before the
fix, the three-byte result appeared complete. The changed scan now keeps
the three-byte observation for inspection, marks it incomplete and exits
2 in the CLI. A quiet repeat counts four bytes.

[The metadata reader](src/bst_tools/cas/ref_scan.py) checks the opened
file before and after reading it. A disposable SQLite manifest holds names
and stat information until package aggregation finishes. A second walk
reopens the root and reconciles the entire selection. Each source and
artifact root has a separate manifest. [The regression tests](tests/cas/test_explore.py)
cover replacements, additions, removals and garbage collection on both
cold and warm indexes. [Live scans](docs/cas.md#compare-before-and-after-a-build)
still have race windows, including collection of file objects after
the final probe. [P57](roadmap.md#p57) covers object presence checks.

<a id="a32"></a>

### A32. An equal-size change of tree and ownership can disappear

**Resolved in [P56](roadmap.md#p56).** Give `p/lib` tree A, `p/tool`
tree B and `p/llvm` tree A. Each contains a distinct three-byte file.
Switch LLVM to B under the same key. Both observations retain six bytes.
The [driver](benchmarks/cas_explore.py) now reports LLVM's changed key,
a gain of three exclusive bytes for lib and a loss of three for tool.
The original comparison reported zero changes.

[Private inventories](src/bst_tools/cas/bindings.py) retain one record
per alias. The comparison groups selected root pairs by strong key within
each package. Set comparisons avoid multiplying the old and new ref counts.
[Tests](tests/cas/test_bindings.py) include swaps of roots between keys
and swaps of pairings under one key. A change in exclusive byte count can
reveal a sharing change. Equal counts cannot prove the same blobs are
shared. [P58](roadmap.md#p58) covers file membership and gross turnover.

<a id="a33"></a>

### A33. Shared files were reopened for each path

**Resolved · [P57](roadmap.md#p57).** Each of 64 keys has a distinct tree
containing one unique 64-byte file and 32 names for one shared nine-byte
blob. Both [benchmark](benchmarks/cas_explore.py) scans retain 64 variants
and 4,105 unique bytes. The table counts operations per scan.

| Index | Tree hits | Shared blob opens before → after | All file probes | Directory verifications | File reads |
| --- | ---: | ---: | ---: | ---: | ---: |
| Cold | 0 | 2,048 → 2 | 130 | 192 | 0 |
| Warm | 64 | 2,048 → 2 | 130 | 128 | 0 |

[The temporary membership table](src/bst_tools/cas/presence.py) maps each
object to all consuming trees. File probes use the full hash and size.
Directory checks remain separate, including the initial cold decode.
After metadata reconciliation or the second identity query, the reader
rechecks each distinct object. Late failures reach all affected refs.
The explorer recomputes sharing among survivors and rejects publication
of a partial baseline. Content readers still verify checksums. These
counts measure work on a synthetic cache. The second pass adds work for
unique files, so the elapsed time depends on sharing and storage speed.

<a id="a34"></a>

### A34. Equal endpoints can hide repeated pressure

**Resolved in [P58](roadmap.md#p58).** An observed A → B → A for one
package with disjoint three-byte files shows six incoming bytes and a
returning key. Omitting B leaves an explicit gap. The [replay tests](tests/cas/test_turnover.py)
remove both CAS and refs before analysis. The prior two-scan comparison
remains available for aggregate reports and private key-to-tree inventories.

[Export](src/bst_tools/cas/observation.py) streams memberships from the
validated scan's temporary tree table. [Offline replay](src/bst_tools/cas/turnover.py)
joins each selected package to its distinct tree roots and retains two
adjacent sets in disposable SQLite. A separate global union accounts for
sharing before ranking or filtering. A gap starts a new key-return history.
[The guide](docs/cas.md#rank-cache-turnover-offline) explains the explicit
worker and sequence contract and the limits of sampling.

Run `python3 contrib/bst-tools/benchmarks/cas_turnover.py` from the repository
root. Two synthetic observations with one million file memberships each
occupied 69,227,246 bytes apiece. The export and replay process peaked
at about 39 MiB RSS on Linux with Python 3.12. This measures one fixture.
Temporary disk usage and memory vary with package overlap and report size.

<a id="a35"></a>

### A35. Package pressure and repeated job time use different identities

**Resolved in [P59](roadmap.md#p59).** BuildStream
[normalizes artifact names](../../src/buildstream/element.py) by flattening
directories and dropping the extension. Both `a/b.bst` and `a-b.bst` can
produce `a-b`. The [pressure reader](src/bst_tools/tree/cache_pressure.py)
uses normalization to detect conflicts. Only an explicit mapping from a
qualified name to its artifact package and an exact full key can confirm work.

[Turnover](src/bst_tools/cas/turnover.py) exposes changes and checks requested
keys before recycling the older file set. The audit joins these records to
the saved scheduler jobs and shares the result with terminal review. A loss
list belongs to the interval. Each grower excludes its own losses from its
subtotal. The first sampled return closes a loss even when a pull or an
unknown writer restored it. [The synthetic series](tests/tree/test_cache_pressure.py)
attributes 17 seconds to one returning build despite two simultaneous
growers. The report leaves the cause of the loss open.

<a id="a36"></a>

### A36. A changed CAS files tree has no direct release lookup

**Resolved in [P60](roadmap.md#p60).** The
[private selector](docs/release-scope.md#follow-a-cached-variant)
projects the installed roots for one observed package and full key
before opening the index. A manual mapping to a repository and qualified
element narrows the public declarations. Every matching output remains
a candidate. Transport selection, verified imports, containment and
assembly keep their own evidence. The index never stores the mapping.

<a id="a37"></a>

### A37. A journal accepted by usage cannot enter downstream review

**Resolved in [P61](roadmap.md#p61).** The
[regression test](tests/tree/test_trace_budgets.py) inserts 1,120 requests
with 60,000-character executable names before the first request in
[usage-tool.jsonl](tests/tree/contracts/usage-tool.jsonl). The resulting
67,259,532-byte journal previously passed `bst-usage --max-bytes 75497472`
but failed downstream at line 1,122. All four commands now reject the
same line at the default and reproduce their small-fixture JSON at 72 MiB.

The [shared collector](src/bst_tools/tree/usage_review.py) creates a fresh
budget and run ID set per side. The [reader](src/bst_tools/tree/trace.py)
bounds reads by the tightest remaining allowance, including on stdin.
[Hints](src/bst_tools/tree/hints.py) propagate the chosen limit to impact.
Release publication retains its independent document and work budgets.

<a id="a38"></a>

### A38. Streaming subprocess errors are materialized in full

**Resolved in [P62](roadmap.md#p62).** A failed checkout that wrote
4 MiB of ASCII diagnostics previously produced a 4,194,304-character
exception. Replaying a 4 MiB failure with exit code 9 through
[`checkout_stream`](src/bst_tools/artifacts.py) now produced 16,436
characters including the operation, exit code and truncation marker.
The [streaming runner](src/bst_tools/core/process.py) drains stderr
concurrently and keeps 8 KiB at each end without a temporary file.
Diagnostics identify the operation without printing the invocation or
environment. Treat the tool's own stderr as potentially sensitive.

One elapsed deadline covers stdout reads, tar padding and process exit.
The watchdog targets the owned process group on POSIX even if the group
leader has exited. [Grep](docs/grep.md#slow-searches-and-diagnostics)
preserves partial matches and [blame](docs/blame.md#optional-content-comparison)
retains owner metadata without publishing a failed comparison's hashes.

<a id="a39"></a>

### A39. Logical size reports retain a closure per target

**Resolved in [P63](roadmap.md#p63).** The baseline used the [A29](#a29) graph in build
scope with empty manifests for all elements. Counted forward adjacency
lookups inside [size_report](src/bst_tools/tree/size.py), excluding graph
construction. This isolates graph work from artifact I/O.

| Targets and libraries each | Forward visits | Names retained in root closures | Element rows |
| ---: | ---: | ---: | ---: |
| 250 | 94,125 | 62,750 | 500 |
| 500 | 375,750 | 250,500 | 1,000 |
| 1,000 | 1,501,500 | 1,001,000 | 2,000 |

Each root reaches itself and all N libraries. The old library closures
added N(N+1)/2 visits. The [new traversal](src/bst_tools/tree/size.py)
labels each (element, phase) with a single root or marks it shared.
Only two distinct roots need to expand a state. Build and runtime labels
merge by element after the walks finish.

From each leaf, a reverse walk follows parents with one allowed child.
Reversible counts track file paths, digest multiplicity and missing names
on the active chain. A runtime revisit of a build root contributes once.
For branches and cycles, each unresolved closure uses one independent
traversal. Auxiliary graph state remains O(V + E), plus digest counters,
input manifests and report data. General graphs can still take quadratic
or greater work. See [measurements and output costs](benchmarks/README.md#multi-target-artifact-sizes).

---

# Architecture review of bst-tools after P44

Reviewed 2026-12-29 at [498cf88](https://github.com/Mephistophiles/buildstream/tree/498cf8822b4b2f4fa01a4be00b88cb43a30be0f4/contrib/bst-tools).
[Roadmap P45–P53](roadmap.md#after-p44) · [P37 audit](#architecture-review-of-bst-tools-after-p37)

**Keep the standalone commands and the single wheel.** Two problems deserve
attention first. A worker can accept a traced build before checking whether
the selected tracer can run. A statistics query can modify another tool's
SQLite database. Both decisions belong at the point where the shared
adapter first touches the external resource.

The other findings concern how a developer follows one observation from a
build to a decision. A file event belongs to an action in an attempt. Its
owner can be ambiguous even when a provider displayed immediately above it
is unobserved. A release can cite the same attempt for many inputs. Keep
those distinctions through filtering, aggregation and release publication.

## Scope and verification

- Read all 33 [entry points](pyproject.toml) across 24 entry modules.
  Ran the [base wheel exercise](tests/core/headless_smoke.py), including
  help and version checks for every command and offline release replay.
  The full local suite on Linux with CPython 3.12.16 passed 1,295 tests
  and skipped 20. Skips include live BuildStream and BuildBox integrations,
  the fork's history backend and optional comparison tools.
- Used [the static import collector](tests/tree/test_imports.py) over
  `src`, including package initializers and imports inside functions.
  There are 156 modules and 529 internal edges in `bst_tools`, or 158
  modules and 530 edges including `bst_tree`. Topological sorting succeeds.
  Counting entry points whose entry module can reach each dependency gives
  32 for `core.scope`, 25 for `core.project`, 12 for `artifacts`, nine
  for `tree.trace` and four for `tree.usage`. These are possible import
  paths. Commands sharing an entry module can take different branches.
- Replayed local fixtures, generated graphs and journals, and used temporary
  databases and two isolated pipx environments. No production CAS, private
  build log or project was required. The Linux denial in P45 comes from the
  existing incident report. A real worker test is outstanding.
- Keep the [application boundaries](tests/core/test_boundaries.py) and
  the [API version policy](API.md#version-policy). Extend pure analysis
  below CLI and TUI handlers. Keep private BuildStream imports in the
  live environment and optional features out of base wheel startup.

## Coverage of all 33 commands

Each command appears once in this table. The last column identifies the
boundary to protect and where additional work is warranted.

| Area | Commands | Review result |
| --- | --- | --- |
| Graph capture and inspection | `bst-snapshot`, `bst-print`, `bst-browse` | Keep runtime selection at capture and pure reads for saved graphs. Preserve plugin evidence into downstream decisions (A26). |
| Graph change and rebuild | `bst-graph-diff`, `bst-closure-diff`, `bst-key-explain`, `bst-rebuild-select` | Keep declared roles, reachability, observed keys and simulated rebuilds separate. Preserve old snapshots and dual-role fixtures when changing context checks. |
| Dependency queries | `bst-rdeps`, `bst-path`, `bst-paths`, `bst-chains`, `bst-why`, `bst-impact` | P44 shares phase rules. Reverse consumers, shortest witnesses and enumeration of simple paths have different output costs (A29). |
| Build cost and cache history | `bst-plan`, `bst-build-history`, `bst-cache-audit`, `bst-du` | Check log identity and comparability before aggregating durations. A local byte count has a separate evidence source (A22, A26). |
| Recording and diagnosis | `bst-doctor`, `bst-trace` | Share checks for runner selection, project loading and actual file observation. Keep startup failures separate from failed attempts (A21, A23). |
| Dependency decisions | `bst-usage`, `bst-lint`, `bst-optimize` | Separate attempt evidence from provider filters. Preserve the same eligibility rules across consumers, including impact simulation (A24, A25, A27). |
| Project and artifact evidence | `bst-inputs`, `bst-source-files`, `bst-artifact-files`, `bst-origin` | Preserve the distinction between current project, workspace, selected artifact and optional YAML history backend. Plugin checks apply to the interpreter doing the work (A23). |
| Artifact analysis | `bst-cas`, `bst-blame`, `bst-grep`, `bst-elf`, `bst-diff` | Keep local CAS, explicit export and saved archives distinct. Validate index ownership once beneath all local consumers (A22). |
| Release tracking | `bst-sbom`, `bst-review` | Keep shared comparison, independent destination checks and declared tool changes. Reuse verified evidence across input bindings while preserving the identity of every producer (A28). |

## What changed since P37

P38–P41 established [runtime selection](src/bst_tools/core/runtime.py),
[trace compatibility](src/bst_tools/tree/trace_context.py), plugin profiles
and staged installer updates. P42–P43 added [destination requirements](docs/release-review.md#required-destinations)
and [declared metadata](docs/release-review.md#declared-build-metadata)
to both release frontends. P44 moved [scope transitions](src/bst_tools/core/scope.py)
below both graph adapters. Its [measurements](benchmarks/README.md#live-dependency-paths)
cover retained live traversal state. A29 measures a separate cost in
per-target impact analysis.

## Findings after P44

<a id="a21"></a>

### A21. A successful capability check can precede a tracing denial

**Incident and code review · [P45](roadmap.md#p45).** [Doctor](src/bst_tools/tree/doctor_probe.py)
already checks runner version and bind mounts. Its optional probe starts
`trace_cli.main` on a disposable project with independent configuration.
[Recording](src/bst_tools/tree/trace_cli.py) starts the real worker without
requiring that probe. Replaying the diagnostic string
`strace: ptrace(PTRACE_TRACEME): Operation not permitted` through
[the log classifier](src/bst_tools/tree/doctor_trace.py) returns `ptrace`.
This identifies a symptom. Attribution to Yama in the reported incident
came from a separate kernel record.

Extract a shared probe below both commands. Calling today's doctor probe
from trace startup would recurse. Compare the applicable runner, tracer
source, isolation and configuration. Report a mismatch or unavailable
evidence explicitly. A successful host-only check cannot certify a sandbox.
Keep the incident's privilege isolation requirements in [P45](roadmap.md#p45).

<a id="a22"></a>

### A22. A CAS statistics query modifies an SBOM index

**Reproduced on disposable SQLite files · [P46](roadmap.md#p46).** Created an empty release
index with [open_index](src/bst_tools/tree/sbom_index.py), then ran
`bst-cas stats --cas-directory DIR --cas-index FILE --json` against that
file with an empty `DIR/objects`. Exit status was 0. The SBOM application
ID survived, the journal mode changed from `delete` to `wal`, and the CAS
tables `trees`, `analyses` and `verified` appeared alongside `reports`,
`postings` and `occurrences`. On a separate database with one `notes`
table, the CAS open also changed `user_version` from 0 to 1. The SBOM
reader rejected that independent fixture. No row loss was observed.

[CAS initialization](src/bst_tools/cas/index.py) enables WAL before checking
the version and accepts versions 0 and 1 without checking the application.
Both index types use schema version 1. Validate ownership and layout before
persistent changes, including on read-oriented operations. Recognize older
CAS indexes conservatively and leave mixed databases untouched.

<a id="a23"></a>

### A23. Plugin previews depend on pip inside the installed environment

**Reproduced · [P47](roadmap.md#p47).** With `bst-tools` 0.2.0 and BuildStream 2.8.2 in
each environment, passed a one-line `buildstream-plugins==2.7.0` profile
to `install-bst-tools.sh --plugins FILE --dry-run`. The pipx 1.7.1
environment with pip returned 0. The pipx 1.22.0 environment created by
uv without an importable pip returned 1 with `No module named pip`.
The failure occurred before publication. The key difference to test is
whether the selected environment supplies pip. Versions alone cannot tell us.

**P47 follow-up.** [Plugin resolution](install_plugins.py) now runs on
a disposable copy for plugin updates. The [installer](install_suite.py)
selects the pipx backend and [checks the staged versions](verify_install.py)
before publication. The [plugin fixture](tests/core/pipx_plugins.sh)
exercises pip and pip-free uv environments. On a startup failure without
attempts, [trace hints](src/bst_tools/tree/hints.py) identify the recorder
interpreter and suggest a [project probe](docs/doctor.md#check-a-project).

<a id="a24"></a>

### A24. An ambiguous action appears beside an unrelated provider

**Reproduced · [P48](roadmap.md#p48).** Started with the [usage journal](tests/tree/contracts/usage-tool.jsonl)
and [matching snapshot](tests/tree/contracts/usage-graph.json). Added two
direct build providers staging `/usr/bin/ld` with different artifacts
before action 1. Added an `execve` of that path alongside the existing
generator event. Filtering to `--provider lib.bst --only-unobserved`
showed `unobserved lib.bst` followed by `ambiguous owner action 1 execve
'/usr/bin/ld'`. Neither linker provider appeared in the filtered list.
Both were visible with `--file /usr/bin/ld` and had status `unknown`
with reason `overlapping-path`.

[Usage analysis](src/bst_tools/tree/usage.py) correctly keeps ambiguous
events at attempt level. The text layout and suggested commands obscure
that boundary. The action number identifies the recorded action within this attempt.
The same number can recur in another attempt. An executable
observation alone cannot establish which library entered an image.

**P48 follow-up.** The [walkthrough](README.md#after-bst-trace) and
[CLI test](tests/tree/test_hints.py) follow an ambiguous executable from
a filtered list to its candidate artifacts. The text groups these events
by attempt. Replay preserves [the candidates at each observation](BUILD_TRACE.md#p17-which-dependency-supplied-this-input).

For an existing recording, the following sequence works offline. Substitute
the consumer and file path from the affected attempt. Add a matching strict
snapshot when one is available.

```sh
bst-doctor --trace run.jsonl
bst-trace --replay run.jsonl --element app.bst --json
bst-usage run.jsonl --consumer app.bst --file /usr/bin/ld
bst-usage run.jsonl --consumer app.bst --snapshot graph.json --only-unobserved
```

<a id="a25"></a>

### A25. Unresolved observations have one counter and no effect on eligibility

**Reproduced · [P49](roadmap.md#p49).** Inserted a `gap` with reason `unresolved-syscalls`
and count 50,000 before the finish in `usage-tool.jsonl`. With the matching
snapshot, `bst-impact --suggest-build app.bst` retained `lib.bst` in
`usage.eligible`, removed its build role in the simulation and kept its
run role. The positive generator event remained visible. This was a
synthetic gap count. It does not establish 50,000 missed dependencies.

**P49 follow-up.** The [reader](src/bst_tools/tree/trace_backend.py)
now classifies missed observations per action. [Replay](src/bst_tools/tree/trace.py)
flags potentially missed uses and nonzero legacy totals. Usage, simulation
and lint share the result. [Cross-command tests](tests/tree/test_syscall_coverage.py)
compare equal counts with different causes and check both directions of
a baseline comparison. See the [coverage rules](BUILD_TRACE.md#syscall-coverage).

<a id="a26"></a>

### A26. Timing history drops a known plugin difference

**Resolved · [P50](roadmap.md#p50).** Collected v2 history with
`bst-build-history --snapshot usage-graph.json build.log -o history.json`
using [the contract fixtures](tests/tree/contracts). Changed only
`metadata.plugins_sha256` in a copy of the snapshot to 64 hexadecimal
`f` characters. `bst-plan --snapshot changed.json --build-history history.json --json`
reported a complete plan, coverage for three elements and a five-second
serial estimate. The history context contained project, BuildStream
version, explicit options and strictness. The original plugin fingerprint
was absent.

[Timing and series context](src/bst_tools/tree/context.py) now checks the
inventory alongside the four core fields. The [regression tests](tests/tree/test_context.py)
preserve all three measurements and their five-second subtotal while
withholding incompatible forecasts. A series remembers a known inventory
across gaps and starts a fresh forecast pool on a known change. Cache
reports still classify key changes from key evidence. A changed inventory
can include an unrelated plugin. See the [history policy](README.md#estimating-rebuild-time)
for legacy samples.

<a id="a27"></a>

### A27. A fixed-size trace decision retains every matching event during replay

**Resolved · [P51](roadmap.md#p51).** Repeated the existing generator input record in
`usage-tool.jsonl` within the same action, keeping the staged paths,
provider keys and matching snapshot fixed. Measured Python allocations
with `tracemalloc` around [usage_review.collect](src/bst_tools/tree/usage_review.py)
after preparing the byte buffer. The input is a replay stress fixture.
The live reader normally coalesces identical events within one action.

| Input records | Journal bytes | Peak bytes | Summary bytes |
| ---: | ---: | ---: | ---: |
| 100 | 9,707 | 59,140 | 491 |
| 10,000 | 851,207 | 3,071,595 | 491 |
| 100,000 | 8,501,207 | 30,245,796 | 491 |

All three returned the same eligible provider. Summary size uses
`len(json.dumps(result, sort_keys=True))` on this ASCII fixture. Before P51 the
[collector](src/bst_tools/tree/usage_review.py) built a full report even
for a decision that needed only provider statuses. It now uses the
[summary projection](src/bst_tools/tree/usage.py). The shared replay
validates each event, updates provider evidence and releases the input.
Full inspection retains its witnesses. The [measurements](benchmarks/README.md#dependency-review-memory)
separate repeated observations from distinct ownership and concurrency.
The [tests](tests/tree/test_usage_summary.py) compare both projections
including interleaved attempts, hidden events and malformed footers.

<a id="a28"></a>

### A28. Multiple release inputs replay the same journal repeatedly

**Resolved · [P52](roadmap.md#p52).** Used the [release fixture](tests/tree/test_release_scope.py)
to publish one output with 1, 8 and 32 distinct input IDs and declaration
lines bound to the same verified file, staged path and 916-byte journal.
Counting calls to `trace.replay` during publication gave 1, 8 and 32.
All publications succeeded. The exercise measures repeated work for the
same evidence, without claiming that the declarations represent distinct
producers.

[Publication and revalidation](src/bst_tools/tree/release.py) now group
bindings by file identity. They share the [private journal reader](src/bst_tools/tree/release_journal.py)
with [assembly](src/bst_tools/tree/assembly.py). Each operation reads
and hashes its own bytes. It retains compact observations for requested
paths and checks each binding independently. See the [limits and selection rules](docs/releases.md#shared-input-journals).

The [regression tests](tests/tree/test_release_journal.py) count replays and
compare per-input evidence against independent files. With the original
916-byte fixture, each operation charged 916 bytes. The legacy fixture
omits the declared output tree, so assembly reported `output-tree-missing`
for each source.

| Bindings | Replays per export before | Replays per export, validation or assembly after | Work units per export or validation |
| ---: | ---: | ---: | ---: |
| 1 | 1 | 1 | 5 |
| 8 | 8 | 1 | 19 |
| 32 | 32 | 1 | 67 |

A second exercise repeated the same staged read in one action and
included a matching tree. Eight bindings to the 41,943,812-byte journal
succeeded in all three operations. Each operation charged the journal
once. Charging it eight times would exceed the 256 MiB batch allowance.
The [three-repository exercise](docs/release-review.md#three-repository-check)
also passed with direct, cold and warm searches.

<a id="a29"></a>

### A29. Consumer analysis revisits a shared tail for every target

**Resolved · [P53](roadmap.md#p53).** Reused the [A20 shape](benchmarks/README.md#live-dependency-paths)
in a snapshot. Each of N targets has a build edge to library zero, followed
by a chain of N libraries connected by run edges. Queried library zero in
build scope. Counted calls to `__getitem__` on the forward adjacency
dictionary, excluding its creation, reverse walks and rendering.

| Targets | Saved paths | Why | Impact consumers before P53 | Impact target rows |
| ---: | ---: | ---: | ---: | ---: |
| 250 | 250 | 500 | 62,750 | 250 |
| 500 | 500 | 1,000 | 250,500 | 500 |
| 1,000 | 1,000 | 2,000 | 1,001,000 | 1,000 |

[Saved paths](src/bst_tools/tree/model.py) stop at the destination.
[Why](src/bst_tools/tree/graph_why.py) cuts outgoing edges there.
[Consumer analysis](src/bst_tools/tree/impact.py) must also report
consumers in cycles through the destination. Before P53 it built and
reversed a full scoped graph for every target.

P53 works backwards from the destination once per scope. The resulting
forward edges distinguish the first build hop from runtime revisits of a
target. A separate forward BFS from each selected target uses sorted
children to preserve shortest-path ties. Every state it visits can
reach the query. A consumer with both a direct edge and a longer route
appears only in the direct list.

The [benchmark](benchmarks/README.md#impact-consumers) recorded 4,000
forward visits and one reverse expansion over 2,000 incoming edges for
2,000 targets. The old search made 4,002,000 forward and 4,000 reverse
visits. The full reports agree for the shared chain, disjoint targets,
a deep destination and a cycle. The latter two produce four million
consumer entries each at this size.

---

# Architecture review of bst-tools after P37

Reviewed 2026-12-29 at [a2da1d2](https://github.com/Mephistophiles/buildstream/tree/a2da1d271ecd1e5f0196b70335ac7c6c9378a889/contrib/bst-tools).
[Roadmap P38–P44](roadmap.md#after-p37) · [P24 review](#architecture-review-of-bst-tools-after-p24) ·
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

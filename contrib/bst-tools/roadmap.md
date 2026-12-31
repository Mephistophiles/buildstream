# BuildStream tools roadmap

[The P63 audit](ARCHITECTURE.md) covers all 33 commands at
[3441bd0](https://github.com/Mephistophiles/buildstream/tree/3441bd0f49f9b4329ec02e2592aa18114a53cd66/contrib/bst-tools).
[P54–P63](#after-p53) are complete. [P45](#p45) still needs a Linux
worker with Yama `ptrace_scope=2`. It can be verified independently.

<a id="next-stages"></a>

## Priorities after the P63 audit

**Next is [P67](#p67).** Keep live artifact listings and previews
consistent. [P66](#p66) connects [historical tree changes](docs/cas.md#investigate-a-changed-tree)
to [release declarations](docs/release-scope.md#follow-a-cached-variant)
using a single capture. Interfaces for P67–P73 are proposed.

| Phase | Deliverable | Builds on | Status |
| --- | --- | --- | --- |
| [P64](#p64) | Check size evidence before enforcing budgets | P63 | Complete |
| [P65](#p65) | Rank newly observed CAS bytes and later rebuilds | P58, P59 | Complete |
| [P66](#p66) | Follow key and tree changes from one capture into releases | P56, P58, P60 | Complete |
| [P67](#p67) | Keep live artifact listings and previews consistent | P22 | Next |
| [P68](#p68) | Validate saved forecasts independently of scheduler agreement | P50, P54 | Planned |
| [P69](#p69) | Replay large traces in SBOM link analysis | P61 | Planned |
| [P70](#p70) | Bound provider work in trace summaries | P49, P51 | Planned |
| [P71](#p71) | Bound simple-chain enumeration on cyclic graphs | P44 | Planned |
| [P72](#p72) | Prune repeated multi-target path and why searches | P53 | Planned |
| [P73](#p73) | Reuse verified file classifications in CAS comparisons | P57 | Planned |

Keep the base wheel usable without BuildStream, protobuf, ELF or TUI
extras. Preserve existing CLI forms, exit codes and [API contracts](API.md#version-policy).
Version incompatible formats explicitly. Update documentation, examples,
schemas, readers and tests together when a report changes. Each phase
must pass its exit test without a production cache or network connection.

<a id="p64"></a>

## P64 — Check size measurements at the CI boundary

[Finding A40](ARCHITECTURE.md#a40) · [Size report](src/bst_tools/tree/size.py) · [Lint reader](src/bst_tools/tree/size_evidence.py)

- [x] Preserve the measurement source for every selected element.
  Distinguish keys asserted by the caller from keys observed during
  checkout or CAS resolution. For offline CI, support a trusted export
  record linking the qualified element, full key and archive digest.
  A digest computed only at import cannot establish the original key.
- [x] Make the evidence level visible in lint. Offer an explicit policy
  requiring bound measurements. Keep existing archive workflows usable
  and document the separate meaning of `--strict-context`. Reject
  contradictory coverage, missing counts and incompatible known totals
  before applying thresholds, even under `--fail-on never`.
- [x] Recompute runtime membership from the selected snapshot. Keep
  per-path logical bytes, content deduplication and skipped kinds distinct.

**Exit test.** Measure 5 and 20 bytes, then supply the old archive for
the new key. The policy requiring a binding must reject the swapped or
unbound input with exit 2. Valid growth exits 1, valid unchanged data 0.
Repeat with altered own bytes, coverage, duplicate elements, incomplete
archives, CAS, a verified export and legacy v1 input.

<a id="p65"></a>

## P65 — Rank new file content across cache samples

[Finding A41](ARCHITECTURE.md#a41) · [Turnover](src/bst_tools/cas/turnover.py) · [Pressure](src/bst_tools/tree/cache_pressure.py)

- [x] For each adjacent pair, split package arrivals into bytes already
  present elsewhere and bytes absent from the previous global union.
  Split the latter by sole or shared ownership at the new endpoint.
  Reconcile the global figure by digest before filtering or ranking.
  Include replacement churn even when a package has zero net growth.
- [x] Add an offline ranking with package presence, distinct strong
  keys, new bytes, bytes already present elsewhere, lost keys and later
  verified rebuild seconds for other packages. Show supporting intervals
  and job IDs in `bst-cache-audit` and `bst-review`. Keep the existing
  membership-based totals available. Count each job once in the summary.
- [x] Keep gaps unknown. Bound temporary SQLite work and output. Do not
  infer hits, writes, disk usage, eviction or a responsible writer from
  sampled refs. Point users to independent worker or quota logs.

**Exit test.** Reproduce A41 with no new global bytes, then add one new
blob referenced by two packages. Show it in both shared columns and
count it once globally. Repeat with an equal-size replacement, alias
loss, a pull, a missing sample and two concurrent growers sharing a
17-second later build. Check ranking stability across `--top` and filters.

<a id="p66"></a>

## P66 — Connect historical CAS observations to release declarations

[Finding A42](ARCHITECTURE.md#a42) · [Observations](src/bst_tools/cas/observation.py) · [Variant selection](src/bst_tools/tree/release_binding.py)

- [x] Compare selected root pairs by strong key between consecutive
  observations. Reuse P56 definitions for files, build trees, pairing
  changes, alias rebinding and identical outputs under different keys.
  Keep aggregate counters separate from known key associations.
- [x] Let `bst-sbom` and `bst-review` select a variant from the same
  sealed observation used for turnover. Validate the entire input,
  including the footer and scope, before returning candidates. Retain
  inventory v1 support and avoid opening the worker's live CAS.
- [x] Keep worker paths and private refs out of release bundles. Require
  explicit repository and element bindings. Separate a tree match from
  declared import, assembly evidence and actual delivery.

**Exit test.** Detect the retained-key root change in A42 despite zero
file turnover. Replay one observation through three repositories with
identical direct, cold-index and warm-index results. Test two files
roots for a key, buildtree-only samples, ambiguous slots, gaps, missing
declarations and a damaged footer after an early matching ref.

<a id="p67"></a>

## P67 — Keep live artifact inspection consistent

[Finding A43](ARCHITECTURE.md#a43) · [Inspector](src/bst_tools/tree/inspection.py)

- [ ] Bind long and plain listings to the same paths and artifact.
  Reuse existing listing parsing where possible. Account for directories,
  whitespace, symlink annotations and junction-qualified names.
- [ ] Check the observed identity across listing and checkout. Invalidate
  previews on identity change or pull and keep cleanup on cancellation.
  Expose unknown identity without presenting a verified association.

**Exit test.** Reject A43's equal-length mismatch in the CLI and browser.
Exercise same-path replacements, a changed key during checkout, a stable
second preview, literal arrows in names and cancellation during refresh.

<a id="p68"></a>

## P68 — Reconcile saved plan estimates

[Finding A44](ARCHITECTURE.md#a44) · [Plan validation](src/bst_tools/tree/plan_validation.py)

- [ ] Check estimate membership against the planned builds. Reconcile
  selected, covered, missing and single-sample counts with per-element
  measurements. Check duration ordering, known sums and forecast
  availability using the producer's timing semantics and numeric precision.
- [ ] Reject impossible saved data before comparing scheduler events.
  Preserve name-only plans, absent estimates, partial history, zero
  durations and context-based suppression of forecasts.

**Exit test.** Round-trip generated plans through `--from-plan --actual`.
Mutate one invariant at a time, including A44. Invalid inputs exit 2
even with an otherwise matching log. A valid forecast can still differ
from observed job time without invalidating the plan.

<a id="p69"></a>

## P69 — Carry trace limits into SBOM link evidence

[Finding A45](ARCHITECTURE.md#a45) · [Inventory CLI](src/bst_tools/tree/sbom_inventory_cli.py) · [Witness selection](src/bst_tools/tree/sbom_report.py)

- [ ] Support the P61 per-journal allowance with `--trace` on the
  single-link inventory path. Name the input and failing limit in
  diagnostics. Preserve record limits and independent release budgets.
- [ ] Retain only relevant archive opens and attempt metadata during
  replay. Read and verify the entire journal. Preserve multiple attempts,
  ambiguous ownership and gaps. An open alone cannot prove linkage.

**Exit test.** At 72 MiB the A45 journal produces the small fixture's
result. Test the default rejection, exact boundary, oversized record,
late corrupt footer, a matching open among 100,000 unrelated events,
and an archive path with multiple owners. Keep map and release limits intact.

<a id="p70"></a>

## P70 — Compute provider statuses without expanding every route

[Finding A46](ARCHITECTURE.md#a46) · [Usage](src/bst_tools/tree/usage.py) · [Review](src/bst_tools/tree/usage_review.py)

- [ ] For summaries propagate evidence over runtime components once
  per attempt. Preserve direct roles, overlapping paths, late staging,
  integration commands, coverage gaps and context checks. Keep paths
  and lists of supplying roots available in detailed `bst-usage` output.
- [ ] Compare decisions from `bst-lint`, `bst-impact` and `bst-optimize`
  against unfiltered detailed reports before applying display limits.

**Exit test.** Repeat A46 up to 2,000 roots with shared and separate
chains. Require linear graph state without materialized root lists in
summary mode. Cover cycles, dual roles, ambiguous inputs and contradictory
attempts. No incomplete review may add a removal suggestion.

<a id="p71"></a>

## P71 — Bound unsuccessful chain searches

[Finding A47](ARCHITECTURE.md#a47) · [Chain enumeration](src/bst_tools/tree/graph_query.py)

- [ ] Prune routes that can reach the destination only through an
  active ancestor. Add an explicit work limit for the remaining search,
  independent of the number of returned chains. Apply it to CLI and API.
- [ ] Preserve deterministic simple paths and existing result limits.
  Distinguish exhaustion from no route and from a truncated list. Never
  return a complete negative when search work ran out.

**Exit test.** Exercise the 8-, 12- and 16-layer fixtures and a deeper
case. Count expansions. Compare complete results with exhaustive search
on small cyclic graphs in all scopes. Test exact work and output limits,
a self-query, and a graph with many genuine paths.

<a id="p72"></a>

## P72 — Share destination reachability across graph queries

[Finding A48](ARCHITECTURE.md#a48) · [Paths](src/bst_tools/tree/model.py) · [Why](src/bst_tools/tree/graph_why.py)

- [ ] Eliminate impossible roots and branches before repeated forward
  searches. Preserve first-hop build rules, runtime revisits, stable
  shortest-path ties and every independent introducer in `bst-why`.
  Avoid retaining a separate predecessor map per target.
- [ ] Share the phase rules with existing live queries and impact
  analysis. Keep graph output order, edge origins and query scope intact.

**Exit test.** Compare against independent traversal on mixed roles and
cycles. Require linear visits on A48 through 2,000 unsuccessful roots
plus one matching root. Report index construction, forward work and
output size separately for nearby and deep destinations.

<a id="p73"></a>

## P73 — Reuse verified content classification in artifact comparisons

[Finding A49](ARCHITECTURE.md#a49) · [Comparison](src/bst_tools/diff/artifacts.py) · [CAS reader](src/bst_tools/cas/index.py)

- [ ] Classify the ELF prefix once per distinct selected file digest
  within one comparison, with final presence and mutation checks.
  Preserve each path's own type, executable flag, owner and change status.
  Never substitute an unverified header probe for content verification.
- [ ] Keep archive behavior and path filters intact. Distinguish verified
  opens, full checksum passes, metadata checks and external analyzer work.

**Exit test.** At 1,000 aliases per side bound content classifications
by distinct selected digests on cold and warm runs. Compare full reports
with the original traversal, including mode-only changes and different
trees sharing files. Test deletion, same-size mutation, cancellation and
a new comparison after replacement.

---

<a id="after-p53"></a>

## Priorities after the P53 audit

**[P54](#p54) through [P63](#p63) are complete.** The remaining
[P45 worker check](#p45) is independent of these stages.

| Phase | Deliverable | Depends on | Status |
| --- | --- | --- | --- |
| [P54](#p54) | Detect conflicting scheduler evidence in CI | P50 | Complete |
| [P55](#p55) | Detect changes during a cache scan | P46 | Complete |
| [P56](#p56) | Retain key-to-tree identity and report content changes | P55 | Complete |
| [P57](#p57) | Reduce redundant CAS file checks | P55 | Complete |
| [P58](#p58) | Rank cache turnover over ordered observations | P56 | Complete |
| [P59](#p59) | Correlate package growth, lost keys and later work | P54, P58 | Complete |
| [P60](#p60) | Follow an observed files tree into release outputs | P52, P56 | Complete |
| [P61](#p61) | Carry explicit trace limits through review and lint | P49, P51 | Complete |
| [P62](#p62) | Bound streaming diagnostics and stalled subprocesses | Shared process runner | Complete |
| [P63](#p63) | Reduce repeated closure work in bst-du | P44, P53 | Complete |

The dependency column shows which stages can proceed independently.
Preserve standalone commands, the base wheel, [API v1 compatibility](API.md#version-policy) and the acyclic
import graph. Keep existing CLI forms working. Proposed report fields
and modes below are design goals. The [CAS guide](docs/cas.md) describes
what can be run today.

<a id="p54"></a>

## P54 — Reconcile scheduler evidence before CI decisions

[Finding A30](ARCHITECTURE.md#a30) · [Log reader](src/bst_tools/tree/build_log.py) ·
[Key evidence](src/bst_tools/tree/context.py)

- [x] Give plan comparison, timing, cache audit and scoped history a
  common classification of successful jobs, failed attempts, skipped pulls
  and key evidence. Preserve the role of each command. A pull contributes
  no local build timing sample.
- [x] Check every successful event before selecting a displayed outcome.
  A matching final build cannot clear a contradictory pull. Separate
  multiple successes from missing jobs. Keep missing, prefix, ambiguous,
  mismatch and full evidence distinct. Preserve name-only replay of old
  plans with no expected key.
- [x] Share duplicate-log detection for repeated input arguments, including
  hard links and stdin. Preserve legitimate retries and distinct logs.
  Keep history merges compatible without claiming cross-file deduplication
  when original log identities are unavailable.

**Complete.** [The A30 regression tests](tests/tree/test_scheduler.py)
replay saved plans and snapshots across all four commands.
A conflicting successful pull followed by a matching build gives exit 1
with `--actual --check`. A skipped pull followed by a matching build
passes. Tests cover missing keys, short prefixes, late collisions, failed
retries, two successes and reused input files across text, JSON, API and
[interactive review](tests/tree/test_review_cache.py).

<a id="p55"></a>

## P55 — Detect observable drift during a CAS scan

[Finding A31](ARCHITECTURE.md#a31) · [Ref reader](src/bst_tools/cas/cache.py) ·
[Explorer](src/bst_tools/cas/explore.py)

- [x] Check the identity of the refs root and each opened metadata file.
  Reconcile the selected names and file identities before publishing
  a complete scan. Keep descriptor-relative reads and reject symlinks.
- [x] Mark observed additions, removals or replacements as incomplete.
  Keep valid rows with bounded diagnostics. Suppress comparisons and
  reject partial baselines. Document remaining races on a live cache.
- [x] Bound temporary state, support cancellation and leave BuildStream
  storage untouched. Keep source and artifact metadata scans independent.

**Complete.** The [replacement case](benchmarks/cas_explore.py) reports
three bytes with `complete=false` and four bytes on a quiet retry.
[Explorer tests](tests/cas/test_explore.py) verify exit 2, equal-size
replacements, deleted directories, new refs and GC on cold and warm
indexes. [Reader tests](tests/cas/test_ref_scan.py) cover limits, symlinks,
independent source scans, cancellation and retry.

<a id="p56"></a>

## P56 — Compare the trees associated with each strong key

[Finding A32](ARCHITECTURE.md#a32) · [Current comparison](src/bst_tools/cas/explore.py)

- [x] Add an opt-in, versioned private inventory. Associate each observed
  project and normalized element with strong keys and selected files and
  build-tree roots, including digest sizes. Keep aliases, unkeyed refs,
  absent trees and multiple bindings for one key explicit.
- [x] Distinguish changed content under a retained key, new keys with
  identical output, changed sharing and changes confined to build trees.
  Compute sharing over the entire scan before filtering or ranking.
- [x] Keep old aggregate reports readable for the metrics they contain.
  Report unavailable detail explicitly. Bound records and total work.
  Avoid embedding large inventories into default command output.

**Complete.** The [turnover case](benchmarks/cas_explore.py) reports
three changes at zero global byte delta. [Inventory tests](tests/cas/test_bindings.py)
cover key and pairing swaps, aliases, absent trees, unkeyed refs, identical
output, scope selection, limits and incomplete observations. See the
[private inventory workflow](docs/cas.md#compare-before-and-after-a-build).

<a id="p57"></a>

## P57 — Share file presence checks inside one scan

[Finding A33](ARCHITECTURE.md#a33) · [CAS index](src/bst_tools/cas/index.py)

- [x] Measure directory verification, file presence probes and actual
  file reads separately. Reuse presence evidence by digest and size in
  a bounded operation-local store. Recheck at the scan boundary and
  account for every affected ref if an object disappears.
- [x] Keep content verification on reads, cancellation, path metadata,
  duplicate paths with distinct names and per-consumer diagnostics.
  No persisted positive presence verdict may outlive the operation.

**Complete.** The [64-tree benchmark](benchmarks/cas_explore.py) opens
the shared blob twice per scan, down from 2,048 on both cold and warm
indexes. Both retain 4,105 unique bytes and 64 variants, with no reads
of file bodies. [Regression tests](tests/cas/test_presence.py) vary
path and tree counts independently and cover late GC, bad sizes,
cancellation, retry, alias diagnostics and the temporary storage limit.
The [live suite](tests/cas/test_cas_live.py) exercises the shared CAS
through grep, blame, ELF, diff and artifact consumers.

<a id="p58"></a>

## P58 — Measure package turnover across cache observations

[Finding A34](ARCHITECTURE.md#a34) · [Offline workflow](docs/cas.md#rank-cache-turnover-offline)

- [x] Support offline comparison of ordered, complete observations from
  one worker, cache, refs root and scope. Store explicit capture intervals
  and stable observation IDs. Reject duplicates and reversed order.
  Surface gaps instead of inferring removals from missing scans.
- [x] Store private per-variant file membership with sizes and bounded
  streaming reads. Compute gross added, lost and retained distinct bytes
  and key arrivals, losses and returns for adjacent observations.
  Separate package deltas from global deltas. Count shared content once
  globally and never sum overlapping package totals.
- [x] Rank by observations present, distinct retained keys, cumulative
  incoming bytes and peak exclusive bytes. Show denominators and unknown
  periods. Keep scans offline after export, with no background collector
  or automatic eviction.

**Complete.** [The replay tests](tests/cas/test_turnover.py) remove
the live cache, compare A → B → A, then omit B. The gap yields unknown
deltas. Cases include alias removal, cleanup of a shared key, filtered
output and inconsistent identities. [The large fixture](benchmarks/cas_turnover.py)
streams two observations exceeding 64 MiB apiece.

<a id="p59"></a>

## P59 — Relate cache turnover to build cost

[Finding A35](ARCHITECTURE.md#a35) · [Cache audit](src/bst_tools/tree/cache_analysis.py)

- [x] Bind each interval explicitly to its worker, pre-build snapshot
  and scheduler log. Resolve project and qualified element through
  an explicit artifact mapping and full key. Mark collisions, missing
  mappings, prefix-only keys and conflicting contexts as uncertain.
- [x] Report successful local builds, pulls, work across different keys
  and same-key repeats separately. For each growing package show other
  keys lost in that interval and later confirmed rebuild seconds for those
  keys. Link each claim to the observation pair and job event.
- [x] Keep overlapping candidate intervals visible. Deduplicate job time
  in totals. Reserve causal eviction claims for independently correlated
  removal evidence. Label sampled presence separately from cache hits.

**Complete.** [The pressure workflow](docs/cas.md#relate-growth-to-later-build-time)
uses the same manifest in cache audit and offline review. [Tests](tests/tree/test_cache_pressure.py)
show two growers alongside a lost library key and one 17-second rebuild.
They cover shared files, pulls, unchanged outputs, manual cleanup,
simultaneous jobs, junctions, flattened names, gaps and plugin changes.
Causation remains unknown without independent removal evidence.

<a id="p60"></a>

## P60 — Find release outputs associated with a cached variant

[Finding A36](ARCHITECTURE.md#a36) · [Release scope](docs/release-scope.md) ·
[Assembly](docs/assembly.md)

- [x] Accept an explicit private mapping to a qualified release element
  and compare its full key and files-root digest and size with declared
  outputs in a pinned scope. Return all candidate output IDs with their
  evidence. Expose missing declarations, conflicts and ambiguous variants.
- [x] Reuse existing release routes for candidate outputs. Show declared
  matches, verified imports, containment and assembled delivery separately.
  A local CAS match alone cannot satisfy a required destination.
- [x] Keep local cache paths, private inventory and journals outside
  published bundles and the shared SBOM index. Preserve offline search
  and the current transport digest selector.

**Complete.** [Follow a cached variant](docs/release-scope.md#follow-a-cached-variant)
with `--cas-variant`. The [three-repository exercise](tests/core/release_workflow.py)
covers identical transports under two keys, a repack and multiple slots.
[CAS tests](tests/cas/test_bindings.py) remove the temporary cache before
direct, cold and warm replay, including absent and build-only trees.
[Release tests](tests/tree/test_release_variant.py) check conflicting
declarations, ambiguous roots and missing deliveries in both frontends.

<a id="p61"></a>

## P61 — Use explicit trace budgets across dependency reviews

[Finding A37](ARCHITECTURE.md#a37) · [Shared review](src/bst_tools/tree/usage_review.py)

- [x] Carry a common, explicit per-journal allowance through usage, lint,
  impact and optimization. Keep the 64 MiB default and 64 KiB record
  limit. Bound aggregate bytes across repeated journals and keep baseline
  and current sides independent.
- [x] Make hints reproduce the selected allowance when supported.
  Report which input and limit failed. Never produce a removal suggestion
  from a partial replay. Keep the release document limits independent.

**Complete.** The [A37 tests](tests/tree/test_trace_budgets.py) replay
the 67,259,532-byte journal in all four commands. A 72 MiB allowance
reproduces the small fixture's JSON. Tests cover stdin, exact limits,
oversized records, duplicate run IDs, invalid footers, independent sides
and aggregate exhaustion. The [P51 benchmark](benchmarks/usage_summary.py)
still retains zero input events in summary mode for 100,000 observations.
See [reviewing large trace journals](README.md#reviewing-large-trace-journals).

<a id="p62"></a>

## P62 — Bound diagnostic output and time for streamed tools

[Finding A38](ARCHITECTURE.md#a38) · [Process adapter](src/bst_tools/core/process.py)

- [x] Keep streaming stdout for archive comparison and ripgrep. Drain
  stderr into a bounded buffer with a visible truncation marker. Include
  the tool, operation and failure reason without exposing environment data.
- [x] Apply configurable deadlines while consuming streams, waiting for
  EOF and draining tar padding. Cancel and reap the owned process group.
  Keep partial output and final coverage consistent with existing contracts.

**Complete.** [Streaming tests](tests/core/test_streaming.py) check
4 MiB diagnostics without disk spooling, successful large streams,
timeouts under continuous output and after EOF, cancellation and a
descendant holding a pipe. [Blame](tests/blame/test_cli.py) covers
failed checkouts and stalled tar padding. [Grep](tests/grep/test_cli.py)
checks validation and partial searches with JSON Lines output.
Both commands accept `--timeout` per streamed operation.

<a id="p63"></a>

## P63 — Bound multi-target size accounting

[Finding A39](ARCHITECTURE.md#a39) · [Size reports](src/bst_tools/tree/size.py)

- [x] Remove retained closure sets per root. Compute root membership
  sufficient for exclusive element totals. Reuse shared suffix metrics
  on chains with multiple roots and keep a bounded general graph fallback.
- [x] Preserve build-root revisits, runtime dependencies, cycles, hardlink
  paths, content sharing, skipped elements and unknown totals. Distinguish
  root-exclusive logical bytes from CAS ownership and disk usage.

**Complete.** [Graph tests](tests/tree/test_size_graphs.py) compare
full reports with independent traversal and bound visits, scans and
traced allocations on shared and disjoint chains. [Archive](tests/tree/test_size.py)
and [CAS](tests/cas/test_consumers.py) fixtures cover logical paths,
identical content and exclusive elements. All 24 [benchmark reports](benchmarks/README.md#multi-target-artifact-sizes)
matched P62 across 250 to 2,000 targets. At 2,000 targets sharing
one chain, forward visits fell from 6,003,000 to 10,000.

---

<a id="after-p44"></a>

## Priorities after the P44 audit

P45–P47 cover tracing permissions, index ownership and pipx plugin
installation. P48 follows observations from sandbox paths to providers.
P49 guards dependency suggestions. P50 preserves build context in timing comparisons.
The final three stages address measured costs in trace, release and graph queries.

| Phase | Outcome | Depends on | Status |
| --- | --- | --- | --- |
| [P45](#p45) | Check Linux tracing permissions before project commands run | P39, P40 | Worker acceptance |
| [P46](#p46) | Reject foreign SQLite files before a CAS write | Existing CAS and SBOM indexes | Complete |
| [P47](#p47) | Install project plugins when the pipx environment lacks pip | P40, P41 | Complete |
| [P48](#p48) | Explain ambiguous file ownership after a trace | P39 | Complete |
| [P49](#p49) | Distinguish gaps that can hide dependency use | P39, P48 | Complete |
| [P50](#p50) | Preserve plugin context across timing and cache comparisons | P39, P40 | Complete |
| [P51](#p51) | Bound retained event detail for dependency decisions | P49 | Complete |
| [P52](#p52) | Reuse one journal across release input bindings | P34, P37 | Complete |
| [P53](#p53) | Reduce repeated traversal in impact reports | P44 | Complete |

P47 is independent of the remaining P45 worker check. The order describes
delivery priority. Only the dependency column
specifies prerequisites. Preserve standalone commands, the base wheel,
offline operation, the acyclic package graph and the [v1 compatibility
rules](API.md#version-policy). Keep historical results and old fixtures
readable. Run the affected CLI, API and TUI checks for each change.

[Completed P38–P44](#after-p37) · [Earlier milestones](#priorities-after-the-p33-audit)
· [Release tracking](#release-tracking-and-shared-analysis)

For current workflows, see [what to run after recording](ARCHITECTURE.md#a24),
the [three-image exercise](docs/sbom.md#three-image-exercise),
[cross-repository search](docs/release-scope.md) and
[release comparison](docs/release-review.md).

<a id="p45"></a>

## P45 — Check Linux tracing permissions before the build

[Finding A21](ARCHITECTURE.md#a21)

A local build failed across multiple elements when `strace` reported
`PTRACE_TRACEME: Operation not permitted`. The kernel logged a Yama denial
at `kernel.yama.ptrace_scope=2`. The same build progressed at scope 1.

- [x] Extend [bst-doctor](src/bst_tools/tree/doctor_probe.py) to report Yama
  scope, the selected BuildBox runner and version, and the tracer's effective
  `CAP_SYS_PTRACE` in the tracee's user namespace. Mark unavailable evidence
  as unknown. An `EPERM` alone cannot distinguish Yama, AppArmor or seccomp.
- [x] Before [bst-trace](src/bst_tools/tree/trace_backend.py) starts a local
  traced build, run a disposable command with the selected tracer through
  the same BuildBox and bubblewrap configuration. Verify a file event.
  On denial, report one actionable diagnostic before scheduling elements.
  Keep ordinary builds available and mark missing trace coverage explicitly.
- [x] Investigate tracing at scope 2 with privileges confined to the tracer.
  A direct bubblewrap `--cap-add` test also granted the capability to the
  child. Verify what the runner accepts and test inheritance through exec.
  Never change host sysctls automatically or grant build scripts extra rights.

The [shared fixture](src/bst_tools/tree/doctor_probe.py) calls the worker
directly. The [scheduler guard](src/bst_tools/tree/trace_backend.py)
runs after remote selection and before enqueueing. A failed check leaves
a replayable journal with no attempts. The check covers the trusted
fallback. Project-staged binaries and per-action differences remain
outside its scope. See [diagnostics and limitations](docs/doctor.md#trace-preflight).

The bundled Linux BuildBox 1.4.25 rejected `--cap-add`. No capability
grant or host policy change is shipped. The [worker test](benchmarks/trace_preflight.py)
also exercises an isolated seccomp denial. Keep the scope 2 acceptance
open until tested on a worker configured with that policy.

**Exit test.** On a Linux worker, exercise scope 1 and scope 2 with a real
local runner. Verify that a denied probe runs no project commands and
produces no false unused-dependency findings. Accept a scope 2 solution
only if events are captured, the build shell and its children lack
`CAP_SYS_PTRACE`, and the host policy stays unchanged.

<a id="p46"></a>

## P46 — Protect SQLite indexes from cross-tool writes

[Finding A22](ARCHITECTURE.md#a22) · [CAS index](src/bst_tools/cas/index.py) ·
[SBOM index](src/bst_tools/tree/sbom_index.py)

- [x] Give the CAS database a distinct application identity. Inspect identity,
  schema and layout before changing journal mode, creating tables or pruning.
  Check the requested CAS root before initializing storage.
- [x] Cover new empty files, recognized legacy CAS v1 files and current
  databases. Upgrade a recognized layout transactionally. Reject ambiguous,
  foreign and mixed files with recovery guidance that preserves the original.
- [x] Apply the check at shared index open, including statistics, lookup,
  artifact inspection and TUI operations. Preserve read-only CAS object
  access and the distinction between indexed metadata and live ownership.

The [shared open routine](src/bst_tools/core/sqlite_index.py) checks the
complete layout under a write lock. CAS v2 carries the BSTC application ID.
Only an exact untagged CAS v1 layout upgrades in place. SBOM retains BSTI
and rejects mixed files, including those created by an older CAS writer.

[CAS Explorer](docs/cas.md#explore-retained-packages) uses the same
boundary. It ranks local packages by retained keys and deduplicated
bytes and compares two scans. Confirm repeat builds with the existing
[cache audit](README.md#auditing-cache-efficiency).

**Exit test.** Run `bst-cas stats`, lookup and prune on disposable SBOM,
unrelated and mixed databases. Require exit 2 and unchanged application ID,
schema, journal mode and contents. Verify the reciprocal rejection by
`bst-sbom`. Exercise fresh and legacy CAS, failed upgrades, warm hits and GC.

<a id="p47"></a>

## P47 — Resolve plugin profiles outside the active tools environment

[Finding A23](ARCHITECTURE.md#a23) · [Profile guide](docs/core.md#project-plugin-profiles)

- [x] Detect the installer backend and resolver capabilities. Resolve the
  requested pins against the installed suite, selected extras, constraints
  and recorder version even when the tools interpreter lacks pip.
- [x] Keep preview, candidate verification and publication separate. Use
  the verified resolution for installation, including a local wheelhouse.
  Leave system Python, other pipx environments and live links unchanged
  during preview or failure. Keep project plugin selection explicit.
- [x] On a startup failure with zero attempts, suggest a targeted
  `bst-doctor --probe-project` check. Show which interpreter needs the
  plugin. Preserve the original error without copying raw logs into a journal.

**Exit test.** Exercise pip-backed and pip-free uv-backed pipx environments
with the [plugin fixture](tests/core/pipx_plugins.sh). Preview and apply
one compatible profile, load the target in the recorder, then try an
incompatible profile and an interrupted update. Verify offline recovery,
unchanged unrelated installations and no global pip requirement.
The [recovery fixture](tests/core/pipx_recovery.sh) also checks that
a version mismatch after the backend dependency check prevents publication.

<a id="p48"></a>

## P48 — Explain who staged a file after tracing

[Finding A24](ARCHITECTURE.md#a24) · [Usage evidence](BUILD_TRACE.md#p17-which-dependency-supplied-this-input)

- [x] Add a tested [after bst-trace walkthrough](README.md#after-bst-trace). Start
  from a journal. Check the run and attempts, replay one consumer, inspect
  a path, then compare a matching snapshot and simulate a build-role edit.
  Include failed starts, cache hits and missing context.
- [x] Separate attempt-wide ambiguities from filtered provider rows in
  text. Explain the action number and operation. Suggest a shell-quoted
  `--consumer` plus `--file` query for that path. Respect the original
  limits, stdin, machine output and hint settings.
- [x] Expose candidate owners at observation time through [shared replay](src/bst_tools/tree/trace.py).
  Preserve stage order, artifact identity and later overlaps. Keep the
  JSON distinction between a missing owner and an attributed input.
  Never infer the winning owner from stage order alone.

**Exit test.** Two providers stage `/usr/bin/ld`. A third stages a library
with no witness. Filtering to that library must keep the ambiguous exec
visibly separate. Following the hint must show both candidates. Check
an earlier unique event, a later overlap, a retry and parallel attempts.
The existing dependency statuses and CI decision must remain unchanged.

<a id="p49"></a>

## P49 — Explain the quality of syscall coverage

[Finding A25](ARCHITECTURE.md#a25) · [Recorder](src/bst_tools/tree/trace_backend.py) ·
[Decision rules](src/bst_tools/tree/usage.py)

- [x] Count actionable gaps by reason and action, including unresolved
  relative names, undecodable paths and truncated records. Separate
  zero-byte reads and non-event lines. Keep raw arguments, file contents
  and environment variables out of the trace.
- [x] Add [versioned evidence](BUILD_TRACE.md#syscall-coverage) with explicit handling for older journals
  that only carry an aggregate count. Preserve positive observations.
  Keep dropped records, failed actions and partial coverage distinct.
- [x] Share the decision across usage, impact, optimization and lint.
  Withhold automated removal suggestions when an unresolved successful
  access can hide use. Explain the reason and compare equivalent coverage
  on both revisions. Document the legacy policy and any CI changes.

**[Exit test](tests/tree/test_syscall_coverage.py).** Replay equal-sized gap sets with different causes. A
zero-byte read alone must not imply a missed dependency. A potentially
relevant unresolved open must not become proof of non-use or a baseline
fix. Exercise old journals, malformed input, interruption and event loss.
Verify that a positive read survives every display filter that selects it.

<a id="p50"></a>

## P50 — Preserve the build context of timing samples

[Finding A26](ARCHITECTURE.md#a26) · [Context comparison](src/bst_tools/tree/context.py) ·
[History](src/bst_tools/tree/build_history.py)

- [x] Carry the available plugin inventory fingerprint into new scoped
  histories and series. Compare project, strictness, options, engine and
  plugins through shared field-level decisions. Use explicit matching,
  unknown and conflicting states.
- [x] Apply the decision at collection, merge and consumption. Surface
  the reason in plans, cache reports, cost estimates and review. Preserve
  raw measurements when a comparable forecast cannot be established.
- [x] Keep legacy v1, existing v2 and external engines without plugin
  metadata readable. Document confidence and version any changed contract.
  Keep inventory drift separate from proof of a changed artifact.

**Exit test.** [Regression coverage](tests/tree/test_context.py) repeats A26
using two snapshots differing only in a known plugin fingerprint.
The five-second subtotal remains visible with no
forecast. Tests cover matching inventories, missing metadata, a change
across an unknown middle sample, mixed histories, atomic merge rejection
and CLI/API agreement. See the [compatibility policy](API.md#version-policy)
and [timing guide](README.md#estimating-rebuild-time).

<a id="p51"></a>

## P51 — Compute trace decisions without retaining all witnesses

[Finding A27](ARCHITECTURE.md#a27) · [Collector](src/bst_tools/tree/usage_review.py) ·
[P36 measurements](benchmarks/README.md#usage-analysis)

- [x] Add a summary projection to the validated replay and usage pipeline.
  Update attribution, overlap, runtime suppliers and coverage before
  discarding event detail. Keep full witnesses for interactive inspection.
- [x] Use it in lint, impact and optimization. Preserve attempt identity,
  duplicate-run rejection, key validation, eligibility intersections and
  identical skipped reasons. Validate hidden records through the footer.
- [x] Measure retained events, active ownership, peak Python memory,
  result bytes and elapsed time for repeated inputs and many distinct
  files. Track concurrent attempts separately.

**Exit test.** The [A27 replay and P36 rerun](benchmarks/README.md#dependency-review-memory)
cover 100 to 100,000 selected inputs. Summary replay retains zero input
records at every size. The [regression tests](tests/tree/test_usage_summary.py)
compare decisions, skipped reasons and validation errors with full analysis
and check that witnesses are released before the attempt finishes.

<a id="p52"></a>

## P52 — Read shared release journals once per operation

[Finding A28](ARCHITECTURE.md#a28) · [Publication](src/bst_tools/tree/release.py) ·
[Journal lookup](src/bst_tools/tree/release_journal.py)

- [x] Within one operation, group references to a verified journal and
  build a bounded lookup by attempt, action and staged identity. Recheck
  identity on new operations and keep before and after budgets independent.
- [x] Share parsing between export, revalidation and assembly. Preserve
  each input's exact checks and the different accepted operations for
  publication and assembly. Keep ambiguous owners and missing reads explicit.
- [x] Account separately for unique bytes, binding count and lookup work.
  Bound all three. Keep raw journals private and out of the SQLite index
  and published bundles. Preserve the release manifest and report contracts.

**Exit test.** [Regression tests](tests/tree/test_release_journal.py)
verify one replay for 1, 8 and 32 bindings per operation and identical
evidence with independent reads. They cover separate files with the same
run ID, journal replacement, tree mismatches, missing actions, late
overlaps and independent budgets. The [large journal check](ARCHITECTURE.md#a28)
and the [three-repository exercise](docs/release-review.md#three-repository-check)
passed, including cold and warm indexes.

<a id="p53"></a>

## P53 — Avoid irrelevant traversal in consumer analysis

[Finding A29](ARCHITECTURE.md#a29) · [Impact analysis](src/bst_tools/tree/impact.py) ·
[Scope transitions](src/bst_tools/core/scope.py)

- [x] Identify which scoped states can reach the queried element. Reuse
  the result across targets without mixing consumers from unrelated roots.
  Preserve build-root revisits, dual edges, cycles and tie breaking.
- [x] Keep the shortest path, direct consumers, transitive consumers and
  affected targets identical per scope. Keep simple-chain enumeration
  independent. Bound auxiliary storage without per-root closure caches.
- [x] Compare against the current implementation and an independent
  reference on shared and disjoint graphs. Count forward and reverse
  visits, retained state, result entries and first versus repeated queries.

**Exit test.** The [benchmark](benchmarks/README.md#impact-consumers)
shows linear traversal at the first library for 250, 500, 1,000 and
2,000 targets. All 32 reports match P52, including repeated queries,
deep paths and cycles. [Consumer tests](tests/tree/test_impact_consumers.py)
check independent results and visit counts. The [P44 storage checks](tests/tree/test_dependency_paths.py)
and [acyclic import guard](tests/tree/test_imports.py) pass.

---

<a id="after-p37"></a>

## Priorities after the P37 audit

**P38–P44 complete.** The [live path benchmark](benchmarks/README.md#live-dependency-paths)
shows the cost of the first query, a repeat and a different destination.
The release workflow now reports tool and snapshot changes alongside
independent checks of required product paths.

| Phase | Deliverable | Depends on | Status |
| --- | --- | --- | --- |
| [P38](#p38) | Single runtime selection for live commands | P37 | Complete |
| [P39](#p39) | Consistent trace eligibility for dependency decisions | P37 | Complete |
| [P40](#p40) | Reproducible project plugins and diagnostics | P38, P39 | Complete |
| [P41](#p41) | Recoverable pipx updates and offline installation | P40 | Complete |
| [P42](#p42) | Independent checks for required release destinations | P37 | Complete |
| [P43](#p43) | Compiler and snapshot changes in release reviews | P37 | Complete |
| [P44](#p44) | Shared scope rules and bounded live path queries | P35, P36 | Complete |

These stages preserve the base wheel, API v1 readers and deterministic
offline operation.

<a id="p38"></a>

## P38 — Resolve BuildStream once per live operation

[Finding A14](ARCHITECTURE.md#a14-a-fresh-installation-can-record-with-an-engine-it-cannot-find-for-queries) ·
[Runtime selection](docs/core.md#choosing-buildstream)

- [x] Use [one resolver](src/bst_tools/core/runtime.py) for live queries.
  Prefer PATH, then the executable in the tools virtual environment.
  `BST_TOOLS_BST` can select an explicit executable or require the private
  engine. Keep a failed command's diagnostic and never retry on another engine.
- [x] Share the selection across graph capture, inspection and checkout,
  including browser sessions and `bst-du`. Keep trace recording pinned
  and preserve the fork-specific provenance launcher. Show the selected
  source, version and pin mismatch in doctor without logging host paths.
- [x] Cover [explicit choices and failures](tests/core/test_runtime.py),
  option forwarding, no-trace installs and offline replay.

**Exit test.** The [pipx job](../../.github/workflows/bst-tools-core.yml)
runs the trace probe and a [live project](tests/core/pipx_live.sh) with
no public `bst` or private bin directory on PATH. It captures a snapshot,
records a build, previews an artifact, checks its owner and searches the
source. A rejecting external executable retains its diagnostic and a
forced private selection still works.

<a id="p39"></a>

## P39 — Apply one trace compatibility rule before suggesting removals

[Finding A15](ARCHITECTURE.md#a15-a-trace-rejected-by-lint-can-still-support-a-suggestion) ·
[Compatibility rules](README.md#when-trace-evidence-is-comparable)

- [x] Share [one decision](src/bst_tools/tree/trace_context.py) across
  usage, impact, optimization and lint. Preserve positive observations
  and the existing key, attempt, loss, observer and output checks.
- [x] Withhold suggestions when BuildStream, project, options or plugin
  context is missing or conflicting. Preserve lint's invalid-input exit
  for known conflicts and skip incomplete comparisons on both revisions.
- [x] Record a [versioned extension](BUILD_TRACE.md#run-context-v1)
  without raw CLI options, host paths or environment values. Keep older
  v1 journals readable.

**Exit test.** [A15 and mixed-run tests](tests/tree/test_trace_context.py)
exclude `lib.bst` when versions differ and preserve the observed tool.
The [compatible control](tests/tree/contracts/usage-tool.jsonl) still
selects the build role. Check single-revision and baseline lint, including
absence of false fixes. The [pipx exercise](tests/core/pipx_live.sh)
compares a real recording with its snapshot.

<a id="p40"></a>

## P40 — Reproduce the project's plugin environment

[Finding A16](ARCHITECTURE.md#a16-host-checks-cannot-establish-project-plugin-readiness)

- [x] Support a [user-selected set](docs/core.md#project-plugin-profiles) of pinned plugin requirements and
  constraints for the tools environment. Preview changes and detect
  conflicts with the recorder pin. Never install packages just because
  a project references them. Leave external and provenance environments
  under their respective owners' control.
- [x] Let [doctor](docs/doctor.md#check-a-project) explain which environment supplies each capability,
  including plugin versions, missing distributions and native prerequisites.
  Offer an explicit, time-limited target load to test project plugins.
  Default checks must not run project code.
- [x] Record available plugin identity through P39. Document how to
  diagnose a project that loads in external `bst` but fails in the recorder.
  Include fresh Linux, headless, no-trace and provenance installation cases.

**Exit test.** A [pip plugin fixture](tests/core/pipx_plugins.sh) fails the requested probe
with a precise missing-package diagnostic. Installing the selected profile
makes both private snapshot and recording work. A conflicting pin fails
before mutation. System Python and a separate pipx `bst` stay unchanged.

<a id="p41"></a>

## P41 — Keep a working installation through failed updates

[Finding A17](ARCHITECTURE.md#a17-link-rollback-and-environment-recovery-have-different-boundaries)

- [x] Prepare and verify a candidate before switching existing commands,
  preserving executable shebangs and pipx ownership. Define [recovery](docs/core.md#updates-and-recovery) for
  interrupted publication, repeated upgrades, uninstall, legacy migration
  and a separately failing provenance installation.
- [x] Reapply the chosen plugin and strace profile. Validate supplied
  wheels against a trusted digest and platform, and key locally built
  wheels by source and recipe. Make private versus system strace selection
  observable on upgrades.
- [x] Document a [wheelhouse procedure](docs/core.md#offline-installation) covering the package, build
  requirements, extras, plugins and native wheel. Test with network
  disabled after preparation. Run dependency and command checks before
  switching links.

**Exit test.** [Inject failures](tests/core/pipx_recovery.sh) at wheel preparation, plugin installation,
dependency validation and [link publication](tests/core/test_pipx_links.py). The previous commands and
plugin versions remain runnable or are restored by documented recovery.
Repeat offline and verify that unrelated links and legacy rollback survive.

<a id="p42"></a>

## P42 — Check required product paths even when both plans omit them

[Finding A18](ARCHITECTURE.md#a18-two-incomplete-plans-can-agree-on-every-reported-destination)

- [x] Accept an [optional list](docs/release-review.md#required-destinations) of expected outputs and paths, bound to
  each release scope independently of its assembly plan. Reject ambiguous
  bindings and stale input. Keep existing route comparisons unchanged
  when expectations are absent.
- [x] Check each expected path against that side's inventory and final
  writes. Distinguish an absent required file, unknown origin, verified
  replacement and an explicitly documented generated file. Never assign
  a producer from digest equality alone.
- [x] Report side, output, path and reason through the shared review API,
  CLI and TUI. Keep incomplete evidence distinct from a policy violation.
  [Test direct and indexed execution](tests/core/release_workflow.py) with the original archives removed.

**Exit test.** Require `product:img /opt/codec.dat` in the
[three-repository exercise](docs/release-review.md#three-repository-check).
Omitting the copy on both sides produces two localized gaps and strict
status 2. Restoring one side clears only its gap. Restoring both passes
and preserves the unchanged SDK result.

<a id="p43"></a>

## P43 — Explain build metadata changes even with identical bytes

[Finding A19](ARCHITECTURE.md#a19-a-compiler-change-can-disappear-from-the-release-diff)

- [x] Retain validated tool name/version pairs and saved snapshot
  digest and size in release queries. Track declarations for producers,
  intermediate builds and final consumers along the selected routes.
- [x] Show [metadata differences](docs/release-review.md#declared-build-metadata) separately from content, provider and
  verified inclusion changes. Normalize tool ordering, handle conflicting
  entries explicitly and distinguish missing metadata from tool removal.
- [x] Preserve old bundles and default policy behavior. Version any changed
  report and index contracts. Share the result across CLI, API and TUI.

**[Exit test](tests/tree/test_release_metadata.py).** Changing only clang 17.0.6 to 22.1.3 identifies the build
and affected route, with no change to file bytes or verified relationships.
Check snapshot-only changes, reordered tools, missing metadata on one
side, an unrelated build and a warm index against direct replay.

<a id="p44"></a>

## P44 — Bound live path storage and align scope semantics

[Finding A20](ARCHITECTURE.md#a20-live-paths-retain-a-full-predecessor-map-per-root)

- [x] Share [pure scope transitions](src/bst_tools/core/scope.py) below both adapters. Preserve the
  distinction between a build root and a runtime revisit, deterministic
  tie breaking, existing result shapes and the acyclic import graph.
- [x] Defer [witness construction](src/bst_tools/core/dependency_paths.py) until requested. Bound retained traversal
  state independently of the number of roots for a single destination,
  excluding input and emitted results. Measure repeated queries separately.
- [x] [Compare live and saved answers](tests/tree/test_dependency_paths.py) on generated DAGs, diamonds, multiple
  roots and synthetic cycles in every scope. Track peak memory, visits,
  retained entries and output size on shared and disjoint closures.

**Exit test.** The [1,000-root A20 case](benchmarks/README.md#live-dependency-paths)
returns 1,000 shortest paths with 1,999 indexed edges and 1,001 route
entries. Doubling the fixture gives 3,999 edges and 2,001 entries. Both
adapters recover `A → B → A → C` in build scope. The [P36 benchmark](benchmarks/usage.py)
retains its visit and output counts.

## Priorities after the P33 audit

The [P33 baseline](https://github.com/Mephistophiles/buildstream/tree/e8042dacce4d01a40372cb9666c291d7a616be82/contrib/bst-tools)
has 33 commands and an acyclic import graph. Keep the single distribution,
headless API v1, independent commands and offline replay. Prioritize the
correctness of CI decisions before optimizing large graphs and journals.

| Phase | Outcome | Status |
| --- | --- | --- |
| P34 | Explain missing file evidence and check the output of traced attempts | Complete |
| P35 | Separate graph queries from saved declarations | Complete |
| P36 | Bound repeated traversal and filtered trace retention | Complete |
| P37 | Separate SBOM command modes and exercise cross-repository CI | Complete |

## P34 — Check evidence for each destination and build attempt

- [x] Check each selected assembly hop against the other release's regular
  files and final writes, in both directions. Report the side, output and
  path of an unexplained surviving file. Preserve legitimate removals,
  moves and verified replacements.
- [x] Share run, loss, attempt, element, key, status and CAS tree checks
  between publication, revalidation and assembly replay. Keep positive
  events from legacy journals distinct from proof of an output tree.
- [x] Keep v1 manifests readable. Test hash and size contradictions,
  missing digests, identical archives with different plans, and a false move.

**Exit test.** With both archives unchanged, drop one copy step while
retaining another for the same consumer. The [CI comparison](docs/release-review.md)
returns `missing-evidence` and status 2 under each strict policy. A
conflicting journal cannot publish a build-use claim. See the
[comparison tests](tests/tree/test_release_compare.py),
[trace binding tests](tests/tree/test_release_scope.py) and
[assembly replay tests](tests/tree/test_assembly.py).

## P35 — Preserve the meaning of scoped graph queries

- [x] Save graph query parameters in a separate versioned JSON file.
  [Six commands](README.md#saving-and-replaying-graph-queries) and
  [API v1](API.md#saved-graph-queries) replay them against an explicit
  full graph. Reject scoped snapshot writes before opening the destination.
  Keep snapshot versions 1–3 readable.
- [x] Compare paths, reverse dependencies, impact and semantic roles with
  an independent per-root traversal on 80 generated graphs with shared
  roots, dual roles and cycles.

**Exit test.** A and B are roots with build edges A → B and B → C.
[Replaying the saved build query](tests/tree/test_saved_query.py) reaches
C only from B across JSON, gzip and packed storage. Changing the second
edge to runtime makes C reachable only from A. The [base wheel smoke
test](tests/core/headless_smoke.py) also replays across snapshots offline.

## P36 — Reduce repeated work in usage analysis

- [x] Propagate direct build roots through shared runtime components.
  Preserve the ordered supplier list and the example path from the
  first reaching root. Keep direct paths for direct inputs.
- [x] Validate filtered attempts without retaining their event lists.
  Preserve ownership checks, retry isolation, loss accounting and footer
  checks. Count hidden observations when deciding provider status.

**Exit test.** [Regression tests](tests/tree/test_usage_scaling.py)
compare routes with independent per-root walks and check filtered results
and errors against full replay. The [benchmark](benchmarks/README.md#usage-analysis)
covers 250, 500 and 1,000 shared inputs and 100,000 unrelated events.
At 1,000 inputs, adjacency lookups fell from 1,001,001 to 2,001.
Returning every supplier for every staged library still takes space
proportional to the evidence.

## P37 — Separate SBOM modes and test the complete release workflow

- [x] Separate [inventory and ELF options](src/bst_tools/tree/sbom_inventory_cli.py),
  [release modes](src/bst_tools/tree/sbom_release_cli.py), [index handling](src/bst_tools/tree/sbom_index_cli.py)
  and [text rendering](src/bst_tools/tree/sbom_render.py). Preserve
  `bst-sbom` syntax, report schemas and exit codes.
- [x] Use [one offline comparison](src/bst_tools/tree/release_review.py)
  for both frontends. Expose `ReleaseInputs` and `compare_releases` in
  [Python API v1](API.md#offline-release-comparisons). Share selection,
  evidence limits and policy options with `bst-review`.
- [x] Run the [three-repository exercise](docs/release-review.md#three-repository-check)
  from export through CI, including incomplete packaging evidence.

**Exit test.** The [base wheel](tests/core/headless_smoke.py) runs the
[installed commands](tests/core/release_workflow.py) without a project,
BuildStream or Textual. Direct and indexed results agree for verified
imports, nested archives and assembled files. With the original tars
removed, CLI, Python and [interactive review](tests/tree/test_review.py)
identify the missing copy to `product:img` at `/opt/codec.dat`. The
strict gate exits 2 and the unchanged SDK remains accounted for.

## Release tracking and shared analysis

| Phase | Deliverable | Depends on |
| --- | --- | --- |
| P25 | Reliable saved reports and stream contracts | P24 |
| P26 | Actionable help and trace diagnostics | P24, parallel |
| P27 | Portable producer, output and input records | P25 |
| P28 | Exact archive containment and reverse paths | P27 |
| P29 | Cross-repository import and release queries | P27, P28 for combined paths |
| P30 | Exploded images, transforms and trace correlation | P28, P29 |
| P31 | Incremental offline search for large release sets | P28, P29 |
| P32 | Release comparisons, CI policy and interactive review | P29, P30 for assembly claims |
| P33 | Suite-wide dependency boundaries and shared analysis | P24, incremental |

**First usable milestone — P27 + P28.** Starting with three tar files and
their native reports, return the nested image1 → image2 → image3 path and
the reverse explanation without access to any repository. **Second milestone
— P29.** Add pinned repository records so the same query can name the
upstream release and every *known* downstream consumer. Missing repositories
must appear explicitly. P30 adds evidence for bytes that changed form.
P31 is an optimization, never a prerequisite for a correct small query.

Keep standalone commands, [API v1](API.md), snapshot formats 1–3, trace
v1, independent per-image searches, JSON Lines framing and the
[CAS compatibility window](docs/cli.md#compatibility-window). Preserve old
fixtures. New evidence is opt-in. Offline use must work without BuildStream,
a live repository, a local CAS, tracing privileges or Textual.

## P25 — Validate imported evidence before reuse

[Findings A7 and A8](ARCHITECTURE.md#findings-and-priorities)

- [x] Fix the negative and inconsistent `lto_gaps` and `script_gaps`
  reproductions in both saved search and baseline paths. Validate rows,
  types and references before propagation. Derive counters when sufficient
  evidence exists. Preserve the meaning of absent optional v1 tables.
- [x] Introduce bounded readers for profiles, saved plans, history, sizes,
  artifact reviews and imported evidence. Reject duplicate keys, non-finite
  numbers, unsupported versions and truncated input. Keep per-record,
  per-document and aggregate budgets distinct.
- [x] Add machine contracts for diff, ELF and CAS documents and for grep,
  blame and CAS streams. Identify the command mode, version, record kind,
  terminal summary and incomplete/error cases. Keep the existing API
  registry usable without new runtime dependencies.

[Input limits and v1 compatibility](API.md#input-limits-and-saved-evidence) ·
[Output contracts](API.md#output-modes-and-streams) ·
[Import tests](tests/tree/test_saved_evidence.py) ·
[Stream tests](tests/core/test_output_contracts.py)

**Exit test.** Mutate each counter, remove a referenced row and truncate
a stream. Invalid imports exit 2 with a useful diagnostic. Every successful
fixture validates against its published contract. Recheck old v1 reports
and the minimal wheel on supported Python versions.

## P26 — Show what ran and what to do next

[Finding A11](ARCHITECTURE.md#a11-observation-has-no-general-output-binding)

- [x] Give all executables tested, task-based help examples. Start contextual
  next steps with snapshot, trace and usage. Keep hints on stderr, support
  opt-out and forced display, quote paths and omit private option values.
- [x] Distinguish recording a real build from offline replay. Explain cache
  hits, lost records, unavailable tracing, a cached failure and a fresh
  sandbox failure. Point to the affected element's task log.
- [x] Add SBOM hints for missing ELF analysis, unresolved roots, unbound
  archive members and recommended next queries. Never suggest removal
  based solely on absent evidence.

[CLI guide](docs/cli.md#finding-the-next-command) · [Hint tests](tests/tree/test_hints.py) ·
[Live build probe](benchmarks/trace_live.py)

**Exit test.** Exercise `make install docs` with a missing goal, cached
failure, forced retry and corrected Makefile on a disposable project.
Follow the suggested commands. Confirm unchanged stdout, schemas and exit
codes with hints on and off, including JSON and redirected output.

## P27 — Give each published output an identity

[Findings A9 and A10](ARCHITECTURE.md#findings-and-priorities) ·
[Record fields](docs/sbom.md#what-each-producer-should-keep)

- [x] Define a versioned release manifest referencing immutable reports by
  digest and size. Keep repository, revision, source location, configuration,
  architecture, build attempt, output slot, element and full key separate.
  Let non-BuildStream producers supply explicit records.
- [x] Record transport bytes, inventory, native report, CAS tree and
  individual file identities in separate fields. Define exactly which
  bytes are hashed. Bind a native report to the archive it analyzed.
  Label manual assertions and unverified imports.
- [x] Export and validate a portable directory offline. Resolve only explicit
  local inputs. Reject escaping paths, stale references, conflicting IDs
  and partial writes. Keep credentials, raw environments and arbitrary
  command text out of distributable records.

[Portable release guide](docs/releases.md) · [Release tests](tests/tree/test_release.py)

**Exit test.** Two repositories publish the same bytes under the same
element name, and one publishes two architectures. Preserve all occurrences.
Changing only the tar timestamps changes its transport digest and
preserves its inventory digest. Changing an attached report invalidates its
binding. An old report without producer data remains inspectable.

## P28 — Trace intact images through other archives

[Finding A10](ARCHITECTURE.md#a10-cross-image-lookup-stops-at-the-boundary-of-each-image)

- [x] Build an offline graph from supplied records. Start with explicit
  parent inventories and child tar digests. Match regular members by type,
  digest and byte length. Preserve every destination path and multiple
  producers. Distinguish containment from equivalent extracted trees.
- [x] Provide forward and reverse queries through `bst-sbom` with a
  separate versioned result. Return each hop, evidence reference, competing
  origins, coverage and a reason for every stopped path. Keep `--report`
  semantics unchanged. Show the shortest witness first and bound alternatives.
- [x] Allow opt-in inspection of supported nested tar streams. Enforce shared
  limits on depth, expanded bytes, entries, time and output paths before
  descending. Never run embedded code, follow host links or fetch content.
  Mark missing, opaque, cyclic, truncated and unsupported branches.

[Containment guide](docs/containment.md) · [Traversal tests](tests/tree/test_containment.py)

**Exit test.** The [three-image fixture](docs/sbom.md#three-image-exercise)
produces the two-hop archive path in both directions. The loose file is an
independent content match. Include a repeated child, repacked tar, unrelated
identical producer, cycle, missing intermediate and expansion limit. A
partial search cannot claim absence.

## P29 — Find downstream repositories and releases

- [x] Publish the P27 record alongside each release. At consumption time
  record the declaration location, resolved immutable revision, expected
  artifact digest and verified input bytes. Cover junctions, pinned VCS
  sources, downloaded release archives and explicit vendor manifests.
- [x] Import local bundles from several repositories into an explicit
  release scope. Record expected revisions, outputs and collection status.
  Detect stale reports, duplicate occurrences, variant mismatches, moving
  tags and unresolved references. Keep repository discovery separate from
  local analysis. No implicit crawling or authenticated network access.
- [x] Support lookup by source revision, output, element, digest and
  destination path. Group by downstream repository, revision, release,
  variant and image. Let users ask separately about declarations, verified
  imports, build use and final containment. Preserve multiple routes.

[Release scope guide](docs/release-scope.md) · [Release search tests](tests/tree/test_release_scope.py)

**Exit test.** Use three independent fixture repositories plus an unrelated
consumer of identical bytes. From one upstream release list direct SDK
imports, transitive product inclusion and a test-only build. From a shipped
path return the producing revision and packaging steps when supported.
An unpinned tag and a missing repository produce distinct unknowns. Changing
a branch head after export does not change replay.

## P30 — Explain copying, transformation and linking

[Joining evidence](docs/sbom.md#joining-static-analysis-and-traces)

- [x] Accept packaging manifests recording source and destination digests,
  paths, exclusions, renames, order and replacements. Preserve both the
  history and final winner for overlays. Report a partial match when only
  some files survive. Keep heuristic content overlap out of confirmed paths.
- [x] Join build attempts and staged owners to explicitly captured outputs.
  Handle cache hits, retries, failed attempts, overlapping owners, remote
  actions and dropped events. Preserve v1 replay. Prototype optional
  worker evidence only where its overhead and coverage can be measured.
- [x] Connect existing map, ar member, LTO, script, strip and objcopy
  evidence to release outputs. Retain archive-member ambiguity and loader
  scope. Compare an uninstrumented build against the observed build.

[Packaging and linking guide](docs/assembly.md) · [Replay tests](tests/tree/test_assembly.py) ·
[Observed and ordinary builds](benchmarks/assembly_live.py)

The implementation reuses the local v1 file observer. The packaging
manifest provides explicit output mappings. Remote actions remain gaps.
No additional worker instrumentation is enabled.

**Exit test.** Unpack image1, rename one file, overwrite another and drop
a third. Recover only surviving destinations. Follow an archive member
through a linked and stripped library into two products. Verify that an
opened generator, discarded member, unresolved transform and sibling
image's SONAME cannot supply a confirmed delivery path.

## P31 — Scale repeated investigations

[Finding A12](ARCHITECTURE.md#a12-repeated-searches-redo-work-and-expanded-archives-need-budgets)

- [x] Measure direct search on small, shared and disjoint inventories.
  Record cold import, warm query, peak memory, expanded bytes, postings
  visited, time to first result and index size. Include 1, 10 and 100 images.
- [x] Build a disposable local reverse index over report digests and reader
  versions, with separate occurrence and evidence records. Reuse unchanged
  reports. Update atomically, support cancellation and remove stale links.
- [x] Expose coverage and limits in both direct and indexed queries.
  Retain a direct reference implementation for differential testing.

[Index guide](docs/sbom-index.md) · [Benchmark results](benchmarks/sbom-index.md) ·
[Differential and cancellation tests](tests/tree/test_sbom_index.py)

**Exit test.** Indexed and direct results agree on all fixtures, including
ties, incomplete data and cycles. A repeated unchanged query reads no tar
payloads. Updating one report leaves unrelated reports reusable. Rebuilding
the index from saved bundles reproduces the same answers.

## P32 — Review and gate release changes

- [x] Compare like-for-like release scopes. Distinguish new consumers,
  removals, relocated files, provider changes, provenance changes with
  identical bytes, and lost coverage. Show old and new witnesses.
- [x] Add offline paths and producer verification to `bst-review`. Check
  existing artifact attachments against available before/after identities.
  Label manual associations. Share traversal and result data with the CLI.
- [x] Add opt-in CI policies for new confirmed inclusions, forbidden
  providers and missing evidence. Keep existing ELF `--baseline --check`
  semantics. Export references back to native records alongside SPDX.

See the [offline review and CI example](docs/release-review.md).

**Exit test.** A previously reported consumer disappears from collection.
Review shows missing evidence, never a resolved violation. CI
statuses are 0 for valid policy success, 1 for a confirmed policy finding
and 2 for invalid or required-but-incomplete evidence. Test multiple
architectures, profile drift, reordered input and the same bytes from a new producer.

## P33 — Keep the implementation boundaries testable

[Finding A13](ARCHITECTURE.md#a13-the-suite-import-check-misses-a-cas-cycle)

- [x] Move digest parsing below `cas.index` and `cas.batch`, preserving the
  existing convenience function. Expand static cycle checks to the suite
  and keep optional service and alias imports narrowly scoped.
- [x] Split parser and rendering responsibilities from lint, optimization
  and graph queries when touched. Move reusable review calculations behind
  headless functions. Keep the `bst_tree.api` compatibility surface.
- [x] Keep the release model independent of Textual, private BuildStream
  imports, network clients and the local CAS database. Retain installation,
  migration and rollback tests.

[Suite import graph](tests/tree/test_imports.py) · [Service boundaries](tests/core/test_boundaries.py) ·
[Base wheel replay](tests/core/headless_smoke.py) · [Review parity](tests/tree/test_review_cache.py)

**Exit test.** The whole package passes the static cycle check. The base
wheel replays release evidence with no optional extras. CLI and TUI tests
agree with headless results. No alias launches a sibling executable.

## Delivered stages

P0–P14 are documented in the [earlier roadmap](https://github.com/Mephistophiles/buildstream/blob/4e524613094d612ee8e3859f2f59ad78fa7a9bff/contrib/bst-tree/roadmap.md).
P15–P24 and their original verification notes follow. Checked items have
shipped on the branch.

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

Keep full runtime-loader observation, automatic source edits, unbounded
repository discovery, mandatory hosted infrastructure and additional SBOM
formats outside this sequence. Revisit them after measuring gaps in real
release records.

# Observing inputs and following libraries through a build

[bst-trace](README.md#tracing-local-builds) records and replays local
builds. The [Linux experiment](benchmarks/trace_build.py) is the original
prototype on a generated project. [bst-usage](README.md#reviewing-build-dependency-usage)
reviews the recorded inputs. Link evidence and SBOM export are tracked
in [P17–P18](roadmap.md).

The first question is whether a dependency supplied anything a particular
build used. The second is where a particular library went, including copies
embedded in other binaries. Both require file identities and evidence from the
same build. Keep observations separate from declared graph edges.

## Diagnose missing file observations

Use [bst-doctor](docs/doctor.md) to check the selected BuildBox runner
and analyze a journal. The v1 writer now emits separate `missing-bind-mount`,
`missing-sandbox-strace` and `sandbox-path-unset` gaps. Older
`missing-strace-or-bind-mount` records remain ambiguous. A runtime
`buildbox-run-failed` records a failed launch with instrumentation requested.
A `trace-fifo-failed` records failure to create or open the temporary pipe.
Neither includes exception text.

## Run context v1

New [v1 journals](#trace-v1) include a versioned `context` object on
the opening `run` record. The original `bst_version` stays at the top
level. The optional extension uses `format_version: 1` and three
SHA-256 fingerprints encoded as lowercase hex. Missing fields or null
mean unknown. A missing extension identifies a legacy journal. Unsupported
versions, extra fields and malformed fingerprints are errors.

| Field | Recorder input | Snapshot comparison |
| --- | --- | --- |
| `project_sha256` | Literal root project name from the nearest `project.conf` | Hash of `metadata.project` |
| `options_sha256` | Explicit CLI option map, including an empty map | Hash of `metadata.options` |
| `plugins_sha256` | Sorted installed Python plugin inventory | `metadata.plugins_sha256` |

The [encoder](src/bst_tools/tree/trace_context.py) hashes compact JSON
with sorted object keys, ASCII escaping and no extra whitespace. Each
[plugin inventory](src/bst_tools/tree/live_context.py) entry contains
the normalized distribution name, version and sorted triples of entry
point group, name and value for `buildstream.plugins.*`. It reads package
metadata without importing plugins. An empty inventory has a known hash.
The snapshot records this digest only when its selected `bst` is the
one in the current interpreter's scripts directory. Otherwise the value
is unknown. This avoids attributing the recorder's plugins to a separate
BuildStream installation.

This check captures installed Python plugins, including unused ones. It
does not identify the exact plugins loaded, local plugin code, effective
defaults, user configuration or toolchain contents. Existing snapshot
metadata still contains the project name and explicit options. The journal
extension includes no raw option values, project paths or environment dump.
Fingerprints can reveal equality and allow guesses about predictable
values. Keep journals private and avoid secrets in project options.

[Usage review](README.md#when-trace-evidence-is-comparable) compares this
evidence offline. A version match alone is insufficient. Replaying a v1
journal never fills missing fields from the machine performing the review.

## Trace v1

The installed command writes a [JSON Lines journal](tests/tree/contracts/trace.jsonl).
Each line is one object. Replay reads this stream sequentially. The
[report schema](src/bst_tools/tree/report-schemas.json) describes the separate
`--format json` summary. Stream order determines the order of stage events
within an attempt. Concurrent attempts may interleave.

| Record | Interpretation |
| --- | --- |
| `run` | Format version, run ID, BuildStream version, targets, syscall selection and optional [context](#run-context-v1) |
| `attempt` | Run-local attempt number, junction-qualified element, full key when known, initial status and optional artifact directory digest |
| `stage` | Provider name, artifact reference and a batch of normalized destination paths from the actual staging result |
| `request` | Allowlisted executable name or `other`. Multiple requests can share one action. |
| `action` | Attempt-local sequence, command digest, observation mode and optional `tracer` source (`sandbox`, `bundled` or `host`) |
| `input` | First positive witness for a staged path and operation in this action |
| `syscall-summary` | [Classified syscall counts](#syscall-coverage) for one local action |
| `gap` | Missing capability, legacy aggregate count or a classified build failure |
| `finish` | Outcome of a started attempt and optional CAS files digest. Cached and pulled attempts have no finish record. |
| `stats`, `end` | Dropped record count, optional preflight evidence on `stats` and process exit status on `end` |

The optional `stats.preflight` object is exposed as `preflight` in trace
and usage reports. `scope` is the observed host Yama scope (0–3) or null.
`result` is `bundled` or `host` for a verified disposable read. The
action's own `tracer` documents the actual choice during the build.
`ptrace`, `privileged`, `timeout` and `unverified` indicate a blocked
[permission check](docs/doctor.md#trace-preflight). A blocked run has a
nonzero exit and no attempts. Coverage stays unknown. Older journals,
hooks-only builds and remote runs may lack this field.

The optional `observer` field identifies `basic` and `file-access` runs.
Replay labels older journals `legacy`. Request records can identify the
provider issuing a BuildStream integration command. This protects the
provider even without an observed file access. It cannot establish the
resulting file contents.

The `--file-access` observer extends input records with positive reads
(`read` and `pread64`) and successful metadata probes (`access`, `faccessat`,
`newfstatat` and `statx`). Use an updated reader for these journals.
JSON reports keep the original `inputs` and expose the extra observations
as `file_events`. Unattributed extras appear in `ambiguous_files` in usage
reports. Missing descriptor annotations, relative paths and memory-mapped
accesses can leave gaps.

The base collector leaves execution alone. With `--syscalls`, the worker
binds a temporary FIFO into each eligible BuildBox action. A reader filters
the syscall stream in memory. Raw observations never pass through the
artifact log. The probe inside the sandbox can affect execution and is
suitable for trusted projects only. Treat the results as diagnostic data,
not attestation. Remote actions and local actions using a remote action
cache are left uninstrumented.

If a local action lacks staged strace, the automatic fallback first
checks the private `bst-tools-strace` wheel. This path copies a single
static executable alongside the FIFO and never calls ldd. If the wheel
is absent, the fallback looks for the system binary under `/usr/bin`
or `/bin`. This path uses system ldd
with a clean environment, copies the executable and its runtime into
a fresh directory with the FIFO and binds that directory under a random
sandbox path. The explicit loader searches the private directory without
changing the project's PATH or LD_LIBRARY_PATH. BuildStream validates the
original command before the wrapper is added. The mount stays out of
artifact staging and provider attribution. The action can see the copies,
so the tool discards them after each action, including failed actions.

`--no-host-strace` disables the fallback in project actions. After the
disposable preflight succeeds, missing tools and preparation
failures emit `missing-sandbox-strace` with `missing-host-strace` or
`host-strace-runtime` when applicable. Missing bind support and remote
actions never trigger host injection. A tracer present in the sandbox
but broken at runtime does not trigger a retry.

Coverage is `partial` for positive matches and `unknown` otherwise.
An attempt can have observations and gaps at the same time. Absolute
paths outside the stage inventory are omitted. These counters cannot
measure operations invisible to the tracer. A successful open does not
prove a read. A loader opening a library during compilation does not
prove that the linked output contains it.

### Syscall coverage

Recorders with `--syscalls` or `--file-access` set `syscall_coverage_version`
to 1 on the run header. Use an updated reader for these journals. A local
syscall action ends its observation stream with one `syscall-summary`
record containing the attempt, action and `counts`. An empty counts object
is valid. Only fixed categories and positive integer counts are stored.
No raw syscall line, argument, environment value or unmatched path is saved.

| Counts in one action | Interpretation |
| --- | --- |
| `relative-path`, `invalid-path`, `undecodable-path` | A successful operation could not be matched to a safe absolute path. |
| `missing-descriptor` | A positive read lacked a usable descriptor annotation. |
| `truncated-record`, `split-call`, `unparsed-call` | A record exceeded 32 KiB, ended early, was split by strace or could not be interpreted reliably. |
| `zero-byte-read`, `failed-call`, `non-event`, `non-file-descriptor` | Informational counts for empty reads, failures, other lines and known non-file descriptors such as pipes. |

Replay exposes `attempts[].syscall_coverage` with `format_version: 1` and
an `actions` list. Each entry contains an action number and counts. The
first three rows above contribute to `unresolved`. Even one such line adds
`unresolved-syscalls` to the attempt's gaps. A missing summary adds
`missing-syscall-summary`, independently of dropped records and build
status. Both gaps preserve positive witnesses and block negative
inferences. A zero-byte read alone supplies no witness and adds no gap.
An action with no matched syscall still lacks coverage.

Older journals have no classified summary. Replay preserves their
aggregate `unresolved` count. A nonzero total could include a successful
access and blocks build role suggestions. A clean older journal remains
usable with a matching snapshot. Lint compares only equivalent recorder
coverage versions, including when both journals are old.

### Failures and journal limits

On failure, the worker can write a fixed [failure
category](README.md#diagnosing-a-failed-build) as a `gap` before `finish`.
It preserves BuildStream's exception and exit status. Exception strings,
command labels and task log lines stay outside the journal. Missing categories
are inconclusive, including for earlier writers.

The cap is 64 MiB by default, with a 64 KiB maximum per record. Set
`--max-bytes N` on capture and replay to change the total. After the
first oversized event, the journal retains a valid prefix, counts omitted
records and reserves space for the footer. The build continues. Check
`dropped`, per-attempt gaps and `exit_code` before using any evidence.
Missing worker statistics after abnormal termination give `dropped: null`.
Replay rejects an absent final status. Use `--replay -` for stdin.
Carry `--max-bytes` into [offline dependency review](README.md#reviewing-large-trace-journals).
For repeated journals, `bst-lint`, `bst-impact` and `bst-optimize` also
enforce `--max-total-bytes` per side (default 256 MiB).

The [installed CLI test](benchmarks/trace_live.py) checks the clean artifact
against an ordinary build, verifies offline replay, and exercises multiple
targets, warm cache, byte limits, failure, retry, interruption and missing strace. The tests in
[test_trace.py](tests/tree/test_trace.py) also cover interleaving, malformed
input, unavailable and remote actions, redaction and interruption handling.

## First experiment

The [Linux CI probe](../../.github/workflows/bst-tree.yml) builds a compose
target and a manual element on BuildStream 2.8.2. It records actual stage
results, shell requests and BuildBox actions. For the manual element it
instruments just the Ninja command inside the sandbox. Private hooks run in
a separate fixture process. See the [reproduction guide](benchmarks/README.md#build-trace-probe).

In [one CI run](https://github.com/Mephistophiles/buildstream/actions/runs/52269021444/job/161641078556)
two requests (`true` and `ninja`) produced one action. Both `used.bst` and
`unused.bst` staged their headers. The trace showed successful executions
of Ninja, Clang and LLD from `tools.bst` and a successful open of
`/usr/include/used.h`. The depfile listed that header. The LLD map showed
`probe.o` contributing to `linked.o`. This is a relocatable link test.
Archive selection and runtime dependencies remain open work.

| Manual build | Wall time | Peak RSS (KiB) | Hook bytes | Syscall log bytes |
| --- | ---: | ---: | ---: | ---: |
| Clean, ordinary | 0.765 s | 57,696 | 0 | 0 |
| Clean, observed | 0.866 s | 58,164 | 1,912 | 6,646 |
| Warm, observed | 0.465 s | 57,492 | 0 | 0 |

All three runs had identical element keys, artifact directory digests and
file hashes. These single measurements check feasibility only. The warm run
executed no action, so it supplies no new usage evidence. The absence of an
open for `unused.h` on this fixture alone cannot justify removing an edge.

**Collector boundary.** Following the entire BuildStream client with
`strace -ff` caused the BuildBox FUSE stager to exit in
[an earlier run](https://github.com/Mephistophiles/buildstream/actions/runs/52268732262/job/161640111038).
Instrumenting the generated Ninja invocation avoided that interference.
Both clean builds stage the same tools, including strace. This experiment
changes the sandbox command and thus can change its action digest.
Only the original prototype uses the disposable job log for raw syscall
text. The installed command uses the separate FIFO described above.

## Extending the experiment

Run a small project through `bst build` on Linux with
[BuildBox](../../src/buildstream/sandbox/_sandboxbuildboxrun.py).
Compare an ordinary clean build, an observed clean build and a warm repeat.
Use isolated caches for the two clean runs. Match project, options, toolchain
and sources. Record keys, output digests, exit status, elapsed time, peak RSS
and trace bytes. Repeat the ordinary build if outputs differ to check
reproducibility. Mark any instrumentation-induced change explicitly.

1. At [staging](../../src/buildstream/element.py), record each actual import,
   destination prefix, selected paths, order and overwrites. Include integration
   and source staging as separate phases. Track file versions through writes,
   renames and symlinks. Resolve the visible owner at access time.
2. Associate [batched commands](../../src/buildstream/buildelement.py) with
   an element, attempt and sandbox action. Prototype an opt-in process and
   file observer at the local executor. Start with a Linux syscall trace of
   one action and its descendants where the backend permits it. Verify the
   trace reaches the sandbox processes, including work delegated to a
   separate service. Compare with compiler depfiles, linker maps and the
   known fixture. A compiler wrapper alone can supply useful positive
   evidence while missing generators and nested tools.
3. Follow descendants across shell, Ninja, compiler driver, archiver and
   linker. Track working directories, successful reads, file-backed mappings,
   metadata probes, failed lookups, executable loads and output writes.
   Keep the distinction between an open, a read and a probe. Report gaps
   for unsupported observation mechanisms and dropped events.
4. Match outputs to the collected artifact and finally the selected image
   after composition and integration. Compare actual file digests. A
   strip, relink or install step needs its own transformation record.

Keep private BuildStream hooks in a version-tested adapter. If the executor
cannot supply trustworthy descendant coverage, ship import and replay first
and mark command-only traces partial. Preserve the normal sandbox, build
result and exit status. Never inject trace data into the install root.

## Future evidence for usage and SBOM

Extend the v1 journal as more evidence becomes available.
Analysis must work offline with a snapshot and these files. Avoid expanding
every file operation into a snapshot edge. Keep these records joinable.

| Record | Minimum identity and evidence |
| --- | --- |
| Run and attempt | Run ID, project, options, BuildStream version, backend, full junction-qualified element, expected key, observed artifact reference and digest, retry, phase, cache outcome and completion |
| Stage | Attempt, producer artifact, original path, destination, file type and content digest, visible generation, overlap or ambiguity |
| Action and process | Attempt, action ID, process ID scoped to the action and lifetime, parent, executable, working directory, sanitized arguments, result |
| File and link event | Process, sequence, operation, status, resolved file generation, input or output digest when known, evidence source and reference |
| Coverage | Per attempt and event family, collector capabilities, lost events, truncation, unsupported phases, observable intervals and reasons for gaps |

Normalize sandbox paths. Retain only allowlisted argument fields by default,
including safe link inputs where possible. Exclude raw environment values,
response file contents, credentials and host paths. Capture no source payloads.
Bound storage and record redactions that weaken attribution. Support parallel
jobs and retries without joining events by PID, timestamp or short key alone.
Cached, pulled and remote results without matching evidence have unknown usage.
A prior trace may be attached by verified identity with its original run ID.

## P17. Which dependency supplied this input?

`bst-usage` replays v1 staging and input events in order. An earlier
observation retains its owner if another provider later stages the same
path. Subsequent observations at an overlapping path have unknown ownership.
A late stage or an overlap excludes affected providers from the unobserved
list. A recorded observation remains visible even in a failed attempt.

The [path owner index](src/bst_tools/core/ownership.py) is shared with
`bst-blame`. A trace has a separate index for each attempt. Repeating the
same provider and artifact preserves a unique attribution. A different
artifact from the same provider creates an overlap. With `--file`, the
ordered `staged_owners` history includes repeated stages and survives
provider filters. Staging alone never constitutes an observed input.

Both `bst-trace --replay` and `bst-usage` expose ambiguous observations
in their v1 JSON reports. The original JSON Lines journal stays unchanged.
The event keeps `provider` and `artifact` null. To recover its candidates,
take the first `candidate_count` entries of the attempt's
`owner_candidates[event.path]` array. It lists distinct provider and
artifact pairs in first-stage order through the last retained ambiguous
observation of that path. Repeated observations share this array.
For example, if A and B staged the linker before an execution and C
arrived before a second execution, the two counts are 2 and 3. A later
stage with no further observation appears only in the `--file` history.
Neither stage order nor an execution selects a winner.

In `bst-usage`, the attempt's `ambiguous` and `ambiguous_files` arrays
remain separate from provider witnesses. The `--file` text view numbers
each distinct owner once, even when staging repeats. Older JSON reports
without these fields require replaying the original journal to recover
candidates. See the [worked example](README.md#after-bst-trace).

Only successful runs with a consumer key, local syscall evidence attributed
to at least one provider, and no blocking [coverage gaps](#syscall-coverage)
can produce `unobserved` rows. Coverage remains partial even then.
A snapshot supplies paths, never evidence of a file access. For each
attempt, usage analysis visits the runtime graph shared by the direct
build inputs. It groups cycles and propagates the set of supplying inputs
through those groups. Direct dependencies keep their direct path. Other
providers keep a shortest path from the first reaching input in sorted
order, even if a later input has a shorter path.

Replay validates the entire journal. An excluded attempt keeps its current
action and staged owners until it closes. Attempt IDs remain available
for duplicate detection. Snapshot keys are checked for selected attempts
and their staged providers. Within those attempts, hidden inputs still
affect coverage, provider status and uncertainty. Only matching witnesses
are retained for display, along with any required ambiguous observations
and staging history. See the [usage measurements](benchmarks/README.md#usage-analysis).

For dependency decisions, `bst-lint`, `bst-impact` and `bst-optimize` use
a summary of the same replay. Each input updates attribution and uncertainty
before its details are released. Staging still tracks overlapping owners
until the attempt closes. Runtime suppliers are resolved from the accumulated
provider evidence. Only direct build roles contribute statuses to the
decision. The summary keeps action counts and classified syscall coverage,
including evidence of missing summaries. It still validates hidden records
through the footer. Use `bst-usage` or `bst-trace --replay` to inspect
individual observations.

With fixed owners and actions, repeated observations do not accumulate.
Memory can still grow with distinct staged paths, simultaneous attempts,
graph reachability and per-attempt coverage. See the [P51 measurements](benchmarks/README.md#dependency-review-memory).

[Trace review](README.md#simulating-unobserved-build-roles) in `bst-impact`
and `bst-optimize` reuses the same evidence for read-only simulations.
It intersects direct unobserved build roles across all supplied attempts.
The reports separate the consumer's build inputs from cold jobs shared by
other targets. Neither predicted savings nor partial observations establish
that removing a role is safe.

[CI usage checks](README.md#checking-build-usage-in-ci) compare matched
journals from both revisions. A skipped comparison can neither introduce
a warning nor resolve one. The original structural checks still run when
trace coverage is partial.

The following criteria guide future removal experiments. Trace v1 has no
complete-coverage mode and never emits a removal recommendation.
Use [bst-blame](docs/blame.md) for candidate owners and the
[CAS index](docs/cas.md) for inventory when available. Resolve
overlaps using the actual staging sequence. Keep ties unresolved.

| Evidence for the selected attempt | Conclusion |
| --- | --- |
| Header read, tool executed, generator input consumed or library mapped | Observed build use, with the operation recorded |
| Only existence checks, directory enumeration or failed searches | A probe can affect configuration. Keep it visible for review |
| Staged files, complete relevant coverage, no observed use or probes | Candidate for a controlled rebuild in this configuration |
| Filtered out, overwritten, ambiguous, missing or incomplete trace | Explain the reason and withhold a removal recommendation |

A build dependency can bring in a runtime child that supplies every observed
file. Map consumption back through **all** surviving paths. Before suggesting
a direct edge change, use [impact simulation](src/bst_tools/tree/impact.py) to
identify every lost input. Preserve runtime roles, integration side effects
and alternative providers. Test the edit in a disposable project with a clean
rebuild, output comparison and project tests. Scope the result to the tested
options and targets. Never modify the user's YAML or fail CI on silence alone.

## P18. Where did the library go?

[`bst-sbom`](README.md#following-libraries-into-an-image) supports forward
queries from a provider digest and reverse queries from a shipped binary.
The [Linux fixture](benchmarks/sbom_live.py) builds a shared library in
BuildStream, follows an archive through LLD and strip, then checks the
final image through both `bst-sbom --analyze-elf` and saved `bst-elf` JSON.
The two provider reports must agree. GNU ld and ELF LLD input-section rows are the
first supported sources of static evidence. Unsupported map formats,
thin archives and multiple maps for a single output digest are rejected.
[Optimized links and library scripts](README.md#lto-linker-scripts-and-ambiguous-transformations)
can supply additional evidence. Keep build-tool use, link inputs, dynamic
requirements and final image membership as separate relationships.

The [LTO fixture](benchmarks/sbom_lto.py) exercises LLVM Full LTO,
ThinLTO and GCC plugin resolutions. LLVM identifies the ar header offset
in decimal. GCC records the start of the member data in hexadecimal.
Keep the original archives to check these offsets. A symbol redefined by
a linker script cannot identify its original provider. Distinct binaries
can become byte-identical after stripping. Preserve both possible origins
for review. [Cross-image queries](README.md#searching-multiple-images)
evaluate each evidence graph independently.

| Example | Evidence needed | Claim allowed |
| --- | --- | --- |
| `libcodec.a(decode.o)` → `libmedia.so` | Archive identity, member selection and linker map | Selected at link time. Attribute retained code only with supporting section or LTO evidence |
| `libmedia.so` → `player` | Link event and final ELF `DT_NEEDED` | Recorded dynamic requirement. `--as-needed` may drop an offered library |
| `player` → `image.bst:/usr/bin/player` | Artifact identity, install or transformation chain and final manifest | Shipped file with its final digest |
| `libmedia.so` in the image | [bst-elf](docs/elf.md) JSON contexts, target loader profile and matching image files | Candidate provider per root. Runtime loading still requires runtime evidence |

For example, find every shipped player that depends on a shared library
containing code from a particular static archive, even when the archive
itself never ships. Return the chain, evidence and any unresolved hop.
Include plugins copied into the image without inferring `dlopen` behavior.
Keep unresolved SONAMEs, link scripts, discarded sections, LTO and ambiguous
copies explicit. Never infer linkage solely from `-lfoo` or a matching basename.

The [SPDX 2.3 export and CI check](README.md#exporting-spdx-and-checking-image-regressions)
use the same image inventory. SPDX references native evidence rows for
each shipped file and resolved root-to-provider relationship. Retain the
native report to compare loader contexts. The Linux fixture validates
the SPDX document, removes a provider from a second image and checks
that the regression fails CI exactly once when the baseline is updated.

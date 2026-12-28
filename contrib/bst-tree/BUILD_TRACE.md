# Observing inputs and following libraries through a build

The [Linux experiment](benchmarks/trace_build.py) runs on a generated
project. General-purpose tracing, usage analysis and SBOM export are
proposals for [P16–P18](roadmap.md). Command names remain provisional.

The first question is whether a dependency supplied anything a particular
build used. The second is where a particular library went, including copies
embedded in other binaries. Both require file identities and evidence from the
same build. Keep observations separate from declared graph edges.

## First experiment

The [Linux CI probe](../../.github/workflows/bst-tree.yml) builds a compose
target and a manual element on BuildStream 2.8.0. It records actual stage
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
Only the generated project uses this technique. Raw syscall text enters
its disposable job log, so a production backend needs redaction at capture
and an independent output channel.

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

## Data boundary

The proposed `bst-trace` command writes a versioned manifest plus a stream of events.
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

The proposed `bst-usage` command joins the staging ledger to process events. Show the
provider, consumer, dependency path, role, file, operation and witness.
Use [bst-blame](../bst-blame/README.md) for candidate owners and the
[CAS index](../bst-cas/README.md) for inventory when available. Resolve
overlaps using the actual staging sequence. Keep ties unresolved.

| Evidence for the selected attempt | Conclusion |
| --- | --- |
| Header read, tool executed, generator input consumed or library mapped | Observed build use, with the operation recorded |
| Only existence checks, directory enumeration or failed searches | A probe can affect configuration. Keep it visible for review |
| Staged files, complete relevant coverage, no observed use or probes | Candidate for a controlled rebuild in this configuration |
| Filtered out, overwritten, ambiguous, missing or incomplete trace | Explain the reason and withhold a removal recommendation |

A build dependency can bring in a runtime child that supplies every observed
file. Map consumption back through **all** surviving paths. Before suggesting
a direct edge change, use [impact simulation](src/bst_tree/impact.py) to
identify every lost input. Preserve runtime roles, integration side effects
and alternative providers. Test the edit in a disposable project with a clean
rebuild, output comparison and project tests. Scope the result to the tested
options and targets. Never modify the user's YAML or fail CI on silence alone.

## P18. Where did the library go?

The proposed `bst-sbom` command supports forward queries from a provider digest and
reverse queries from a shipped binary. Keep build-tool use, link inputs,
dynamic requirements and final image membership as separate relationships.

| Example | Evidence needed | Claim allowed |
| --- | --- | --- |
| `libcodec.a(decode.o)` → `libmedia.so` | Archive identity, member selection and linker map | Selected at link time. Attribute retained code only with supporting section or LTO evidence |
| `libmedia.so` → `player` | Link event and final ELF `DT_NEEDED` | Recorded dynamic requirement. `--as-needed` may drop an offered library |
| `player` → `image.bst:/usr/bin/player` | Artifact identity, install or transformation chain and final manifest | Shipped file with its final digest |
| `libmedia.so` in the image | [bst-elf](../bst-elf/README.md) JSON contexts, target loader profile and matching image files | Candidate provider per root. Runtime loading still requires runtime evidence |

For example, find every shipped player that depends on a shared library
containing code from a particular static archive, even when the archive
itself never ships. Return the chain, evidence and any unresolved hop.
Include plugins copied into the image without inferring `dlopen` behavior.
Keep unresolved SONAMEs, link scripts, discarded sections, LTO and ambiguous
copies explicit. Never infer linkage solely from `-lfoo` or a matching basename.

Start with a deterministic file and component inventory plus an evidence
report. Export SPDX 2.3 JSON with stable document-local IDs, checksums,
supported relationships and references back to evidence. Keep unknown
supplier, version or license fields explicit where the format allows.
Validate the export and diff two images by component, digest, consumer and
path. Keep build-only tools out of the shipped inventory unless present.

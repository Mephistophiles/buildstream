# Diagnose bst-tools and file tracing

Run `bst-doctor` on the **same Linux worker and in the same environment**
as `bst-trace`. After updating this checkout, pipx users can reinstall
the recorder and the doctor together with
`./contrib/install-bst-tools.sh --force`.

## Make a support report

```sh
# Quick checks, including BuildBox selection. No project build.
bst-doctor

# Use the original private JSON Lines file and an isolated test build.
bst-doctor --probe --trace run.jsonl -o doctor.json

# If there is no journal, test the worker alone.
bst-doctor --probe -o worker.json

# Optional local log analysis and an exact element filter.
bst-doctor --trace run.jsonl --element app.bst --log build.stderr --json

# On another machine, skip all host probes.
bst-doctor --offline --trace run.jsonl --json
```

`--trace` takes the journal produced by `bst-trace -o run.jsonl`. A
`bst-trace --json` summary is a different document. Supply `-` for one
input to read stdin. A selected element filters attempts. The original
build exit code and dropped record count still describe the entire run.

**Share only the reviewed doctor report.** The journal and task logs can
contain project names, credentials and other private data. The doctor
uses structured check IDs, explanations and suggested actions. It includes
package versions, OS and CPU family, counters and up to eight numeric
attempt IDs per gap category. It excludes element names, keys, command
lines, environment values, host and artifact paths and raw tool output.
Unknown gap labels are grouped under `other`. Log markers are clues and
can also occur in messages printed by a project.

`-o FILE` (also `--report FILE`) writes JSON to a **new** file with mode
0600 or more restrictive permissions. Use a fresh name on each run.
`--json` or `-o -` prints JSON on stdout. No report is uploaded.
To map the sample attempt numbers back to project elements locally, use
`bst-trace --replay run.jsonl`.

## Check a project

First check the [profile](core.md#project-plugin-profiles) without
loading a target. Then, only for a trusted checkout, test a real target.

```sh
bst-doctor --plugins plugins.txt --check
bst-doctor --probe-project app.bst -C /path/to/project --timeout 30 --check
BST_TOOLS_BST=private bst-doctor --plugins plugins.txt --probe-project app.bst -C /path/to/project
```

By default `plugins.private` counts distributions advertising BuildStream
entry points in the tools interpreter. With either option the report
includes their names and numeric releases. A profile adds a
`plugins.pin.<name>` check for each distribution. A missing-package
diagnostic can also include the distribution name. Review these identifiers
before sharing a report. The doctor never installs packages.

`--probe-project TARGET` runs strict, non-interactive `bst show --deps none`
with a separate timeout and a 256 KiB output limit per invocation.
Pass project options with repeated `--option NAME VALUE`. Loading can
execute plugin code and use BuildStream caches. It does not build the
target. The probe reports `project.live` for the selected executable and
`project.recorder` for the pinned Linux interpreter. A shared executable
needs one load. An unavailable recorder is marked skipped. External
plugin inventories are unknown. A successful load tests this target
and these options only.

When a build exits before its first recorded attempt, check the original
stderr. With hints enabled, `bst-trace` prints its recorder Python and a
`bst-doctor --probe-project` command for the first target. Repeat any
project options yourself. Replay cannot identify the original interpreter.
The journal omits the interpreter path, raw errors and option values.

If the external CLI loads the target but the recorder reports a missing
distribution, check the plugin package and compatible version in the
project's pip origin. Add the approved pin to your profile, preview it,
install it and repeat the check. Changing PATH alone leaves the recorder
unchanged. If only the external CLI fails, select `BST_TOOLS_BST=private`
or fix the external installation. After changing plugins, capture a new
private snapshot and recording so their plugin fingerprints agree.
Use `--probe` separately to test actual file observation and native tools.

## Interpret the checks

For live project queries, `host.bst` reports the
[selection source](core.md#choosing-buildstream) and checks `bst --version`
with bounded output and a timeout of at most ten seconds. `versions.bst`
is the selected CLI release. `versions.BuildStream` is the package in the
Linux recorder environment. A mismatch is advisory and does not change
the default trace check. Version checks do not load a target or
test its plugins. Use `--offline` with a journal or log to skip host checks.

| Signal | What to check next |
| --- | --- |
| `host.bst` warning | Check the selected executable and its version. Use `BST_TOOLS_BST=private` with the trace extra to use the recorder environment |
| `trace.adapter` blocked | Linux and BuildStream 2.8.2 in the recorder's Python environment. Check the trace extra and project plugins |
| `trace.runner` | Which buildbox-run the adapter chose. A PATH executable can shadow the bundled copy |
| `trace.yama` | The host scope, if readable. A value alone cannot predict sandbox permissions |
| `probe.tracer-cap`, `probe.shell-cap`, `probe.child-cap` | Effective CAP_SYS_PTRACE measured during the disposable test. Unknown means the evidence was unavailable |
| `trace.preflight` | The recording stopped before project build scheduling. Run `bst-doctor --probe` on the original worker |
| `trace.bind-mount` | The current runner's advertised capability. A successful capability query leaves runtime permissions untested |
| `trace.missing-bind-mount` | The runner during that recorded action lacked the capability. Check which runner was selected on that worker |
| `trace.missing-sandbox-strace` | BuildStream could not find strace in the action's virtual filesystem on its PATH. Check for a disabled or unavailable host fallback and run `--probe` |
| `trace.bundled-strace` | The private static tracer is installed. Use `--probe` to verify it works |
| `trace.bundled-action` | A recorded action selected the private tracer. Check `trace.matches` or `trace.reads` for evidence |
| `trace.host-strace` | A local action selected the automatic system fallback. Check `trace.matches` or `trace.reads` for observed inputs |
| `trace.missing-host-strace` | Install the private wheel or the system strace package on the Linux worker |
| `trace.host-strace-runtime` | Check system ldd, shared libraries and execute permission on temporary storage |
| `trace.sandbox-path-unset` | Check the consumer's effective environment with `bst-inputs` locally |
| `trace.missing-strace-or-bind-mount` | Older journals collapsed two causes. Stage records can narrow this down. Only a fresh recording with the updated recorder can distinguish both checks directly |
| `trace.buildbox-run-failed` | The runner failed while a mount was requested. Inspect local stderr with `--log` before attributing the failure to the mount |
| `trace.socket` or `trace.fifo` | Check local IPC permissions, temporary filesystem and path length |
| `trace.remote` or `trace.remote-cache` | The local observer deliberately skipped this action. Consult worker diagnostics or reproduce in a local test build |
| `trace.cache`, `trace.hooks` or `trace.no-actions` | No fresh observed file action for this case. Use `--file-access` on a build that will execute |
| `trace.event-loss` or `trace.missing-syscall-summary` | Check the journal limit and possible interruption. A missing action summary blocks dependency suggestions. |
| `trace.unresolved-syscalls` | Replay the journal for [per-action reasons](../BUILD_TRACE.md#syscall-coverage). Older journals have only a total. |
| `probe.bundled` or `probe.host` | Identifies the tracer that actually observed the test read |
| `probe.run` OK and project tracing blocked | The synthetic fixture worked. Inspect the project's staged tools, command environment and remote execution settings separately |

The general checks also cover the base offline readers, CAS configuration,
optional Python extras, the provenance launcher and external tools for
search and artifact comparisons. Presence checks do not run project
plugins, validate a CAS index or guarantee compatibility with a given project.

## Trace preflight

On Linux, `bst-trace --syscalls` and `--file-access` run the same disposable
test as `bst-doctor --probe` once before enqueuing the local build plan,
even on a warm cache. BuildStream has already loaded the trusted project,
including plugins, and resolved remote settings. Remote execution and
remote action caches skip the local check. Hooks-only recording, ordinary
`bst build` and offline replay require no tracer.

The fixture uses the recorder's Python installation, runner search path,
BuildBox sandbox and FIFO code. It checks a positive read with the trusted
bundled or system tracer in an isolated project. The actual staged binary,
project-specific sandbox settings and action PATH are only known later.
A successful check does not certify them. Inspect each recorded action's
`tracer`, evidence and gaps. `--no-host-strace` prevents injection into
project actions. The isolated test still requires a trusted tracer.

The probe shell reads its own `TracerPid` and checks that both user namespace
handles refer to the same namespace before inspecting the tracer's
`CapEff`. It also checks itself and a child after executing a new shell.
Only reads of fixed marker files signal the results. Missing procfs data
or a namespace mismatch leaves the relevant capability unknown.

A permission failure can involve Yama, AppArmor, seccomp or another policy.
Check the worker's audit log with its administrator. The recorder never
changes sysctls or requests additional capabilities. At scope 2 the probe
requires a verified read and effective `CAP_SYS_PTRACE` confined to the
tracer. A privileged shell or child blocks recording at any scope.
BuildBox 1.4.25 bundled with the tested Linux wheel advertised
`platform:capability` and rejected the bubblewrap `--cap-add` CLI option.
An action-wide capability cannot guarantee tracer-only privileges.

For worker acceptance, run `python benchmarks/trace_preflight.py` from
`contrib/bst-tools` with the recorder installed on workers already at
scopes 1 and 2. The Linux test requires libseccomp. It adds a ptrace
denial only to disposable subprocesses, checks zero attempts and zero
unused candidates, then verifies a hooks-only build under the same
restriction. This extra denial tests error handling independently of Yama.

## What runs locally

The default checks inspect packages and tool availability, try a private
FIFO and Unix socket, load the pinned trace hooks in a child process and
ask BuildStream's selected runner for its capabilities and version. As with
a build, use a trusted PATH. No project targets are loaded or built.
`--offline` only analyzes the supplied files and reports basic platform
and reader versions.

`--probe` additionally creates a temporary local BuildStream project,
private configuration, home and empty cache. It stages the host system's
sh and mkdir with libraries located by ldd. The test project deliberately
omits strace. A real `bst-trace --file-access` action must use the
automatic bundled or system fallback and deliver a matching read through the FIFO.
Real projects prefer their staged tool when available. Use
`--no-host-strace` on bst-trace to disable both fallbacks. The probe
never clears caches or retries user builds.

`--timeout` sets the per-process time limit for the test build (60 seconds
by default). Short helper checks use at most 5 or 10 seconds each.
`--max-bytes` limits each evidence file to 64 MiB by default.
Exit 0 means the report was produced, including when a feature is missing.
With `--check`, blocked or inconclusive trace checks and log findings exit 1.
When only a profile or project load is requested, the exit code covers
plugin and target checks only. Adding a trace, log or synthetic probe
also checks the trace environment.
Missing optional analyzers and unresolved syscall lines alone do not fail
that check. Dependency review still withholds suggestions when an access
could have been missed. Invalid options, unreadable evidence and write errors exit 2.
The doctor still produces a report for invalid evidence when possible.

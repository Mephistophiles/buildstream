#
#  Licensed under the Apache License, Version 2.0 (the "License");
#  you may not use this file except in compliance with the License.
#  You may obtain a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
#  Unless required by applicable law or agreed to in writing, software
#  distributed under the License is distributed on an "AS IS" BASIS,
#  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#  See the License for the specific language governing permissions and
#  limitations under the License.
#
"""Summarize private diagnostics using fixed reasons and counts only."""

from collections import Counter
import re
from itertools import chain
import sys
from contextlib import nullcontext

from .trace import preflight_error, replay


# Gap text and executable names in an imported trace are untrusted. Only
# these known event categories can cross the boundary to a support report.
GAPS = {
    "missing-bind-mount": (
        "blocked",
        "The runner did not advertise bind-mount.",
        "Check buildbox-run --capabilities in the trace environment. Use a local runner with bind-mount support.",
    ),
    "missing-sandbox-strace": (
        "blocked",
        "BuildStream could not find strace on the sandbox PATH.",
        "Run bst-doctor --probe and enable the automatic fallback without --no-host-strace.",
    ),
    "missing-host-strace": (
        "blocked",
        "No private or system strace was available for the fallback.",
        "Update the pipx installation or install system strace on the worker and rerun bst-doctor --probe.",
    ),
    "host-strace-runtime": (
        "blocked",
        "Could not prepare the tracer mount.",
        "Check executable temporary storage. For system strace also check ldd and runtime libraries.",
    ),
    "sandbox-path-unset": (
        "blocked",
        "The build action had no usable PATH.",
        "Set the sandbox PATH to include the staged strace executable.",
    ),
    "missing-strace-or-bind-mount": (
        "unknown",
        "This older recorder combined two different prerequisites.",
        "Check the selected runner and the staged strace tool. Update bst-tools and record a fresh action for separate reasons.",
    ),
    "remote-cache": (
        "blocked",
        "Local instrumentation was skipped for a remote action cache.",
        "Use an isolated local diagnostic build without a remote action cache.",
    ),
    "remote": (
        "blocked",
        "Execution happened on a remote worker.",
        "Inspect worker logs or reproduce the action in a local sandbox.",
    ),
    "hooks": ("warning", "Hooks captured staging only.", "For a new local action use bst-trace --file-access."),
    "cached-failure": (
        "blocked",
        "BuildStream reused a failed result.",
        "Inspect the cached task log. Use --retry-failed for a deliberate new attempt.",
    ),
    "missing-command": (
        "blocked",
        "An executable was missing in the sandbox.",
        "Check the staged build tools and PATH in the task log.",
    ),
    "sandbox-command-failed": (
        "blocked",
        "A sandbox command failed.",
        "Compare the first task error with an uninstrumented build using the same inputs.",
    ),
    "buildbox-run-failed": (
        "blocked",
        "The runner failed with a trace mount requested. The cause is unconfirmed.",
        "Inspect BuildBox stderr with --log and run bst-doctor --probe.",
    ),
    "trace-fifo-failed": (
        "blocked",
        "The recorder could not create or open its temporary FIFO.",
        "Check TMPDIR permissions and support for named pipes.",
    ),
    "no-matched-syscalls": (
        "warning",
        "No successful syscall matched a staged absolute path.",
        "Check the sandbox tracer, task log and --file-access probe before drawing usage conclusions.",
    ),
    "missing-syscall-summary": (
        "warning",
        "A syscall action lacks its final coverage summary.",
        "Check for interruption or event loss and record a fresh run.",
    ),
    "unresolved-syscalls": (
        "warning",
        "Some syscall lines could not be attributed.",
        "Inspect syscall counts with bst-trace --replay. Build role suggestions are withheld for affected attempts.",
    ),
    "no-actions": (
        "warning",
        "An attempt produced no sandbox action.",
        "Select a consumer that actually runs commands.",
    ),
    "invalid-stage-path": ("warning", "Some staged paths were invalid.", "Inspect the staged artifact layout."),
    "unfinished": ("warning", "An attempt did not finish.", "Check for interruption or a truncated recording."),
    "event-loss": (
        "warning",
        "Records were lost or final statistics are missing.",
        "Check available space and increase --max-bytes for the next recording.",
    ),
}

# A match is a clue, never a proof of where a message originated.
LOG_RULES = {
    "mount": (
        rb"(?:bind[- ]mount|mounting|mount\().{0,180}(?:denied|not permitted|failed|unsupported|invalid argument|not supported)|(?:failed|cannot|unable|unknown option|unrecognized option).{0,100}bind[- ]mount",
        "A mount error was mentioned.",
        "Check the selected runner, temporary filesystem and sandbox mount policy.",
    ),
    "namespace": (
        rb"(?:bwrap|namespace|unshare).{0,160}(?:denied|not permitted|failed|disabled|not allowed|cannot create)",
        "A sandbox or namespace restriction was mentioned.",
        "Check whether this worker supports unprivileged local sandboxes.",
    ),
    "ptrace": (
        rb"(?:ptrace|strace:).{0,160}(?:not permitted|denied|operation not supported)",
        "The tracer reported a permission problem.",
        "Check tracing policy for the local build worker with its administrator.",
    ),
    "strace-options": (
        rb"strace:.{0,100}(?:invalid|unknown|unrecognized|unsupported)",
        "A tracer option or syscall may be unsupported.",
        "Check the selected strace for support for -y, -z and the selected syscall set.",
    ),
    "strace-missing": (
        rb"strace.{0,80}(?:command not found|not found|no such file|not executable)",
        "A strace executable or its loader may be missing.",
        "Check the sandbox PATH, executable mode and runtime dependencies.",
    ),
    "bind-capability": (
        rb"missing-bind-mount|does not advertise bind-mount",
        "A missing bind-mount capability was reported.",
        "Check the selected buildbox-run --capabilities.",
    ),
    "sandbox-tracer": (
        rb"missing-sandbox-strace|strace was not found on the sandbox path",
        "The sandbox could not find strace.",
        "Check the sandbox PATH and run bst-doctor --probe to test the system fallback.",
    ),
    "legacy-gap": (
        rb"missing-strace-or-bind-mount",
        "The saved diagnostic combines sandbox strace and BuildBox support.",
        "Use --trace with the journal and --probe for a local check.",
    ),
    "space": (
        rb"no space left on device|disk quota exceeded",
        "Storage exhaustion was mentioned.",
        "Check free space and quotas for the cache and temporary directory.",
    ),
}


def classify(raw):
    return [name for name, (pattern, _, _) in LOG_RULES.items() if re.search(pattern, raw, re.I)]


def read_log(add, stream, limit):
    # Bound memory even for a long log without line breaks. Retain enough
    # overlap for the longest supported marker across a chunk boundary.
    seen = set()
    tail = b""
    while block := stream.read(min(limit + 1, 65536)):
        limit -= len(block)
        if limit < 0:
            raise ValueError("log limit")
        data = tail + block
        seen.update(classify(data))
        tail = data[-512:]
    log_checks(add, sorted(seen), "log")


def log_checks(add, matches, prefix):
    for name in matches:
        _, detail, action = LOG_RULES[name]
        add(prefix + "." + name, "warning", detail, action)
    if not matches and prefix == "log":
        add(
            "log",
            "unknown",
            "No recognized failure marker in the supplied log.",
            "Try --trace with the original JSON Lines journal or --probe.",
        )


def input_error(error):
    # Exceptions can contain private paths, malformed records and element names.
    if isinstance(error, OSError):
        return "Cannot open the trace file.", "Check that the journal exists and is readable."
    message = str(error)
    if message.startswith("No recorded attempt"):
        return "No attempt matched --element.", "Check the exact element name or omit the filter."
    if "byte limit exceeded" in message:
        return "Trace exceeds the input limit.", "Check the file size and --max-bytes."
    if message.startswith(("Truncated", "Incomplete trace")):
        return "The journal is incomplete.", "Check disk space and whether recording was interrupted."
    return "Invalid trace journal.", "Use the original bst-trace JSON Lines file. A --json summary is a different file."


def open_input(path):
    return nullcontext(sys.stdin.buffer) if path == "-" else open(path, "rb")


def journal(add, path, element, limit):
    staged = set()

    def stage(item, filename, owner, first):
        if filename.endswith("/strace"):
            staged.add(item["attempt"])

    with open_input(path) as stream:
        report = replay(stream, element=element, limit=limit, on_stage=stage)
    attempts = report["attempts"]
    modes = Counter(action["mode"] for row in attempts for action in row["actions"])
    statuses = Counter(row["status"] for row in attempts)
    gaps = Counter()
    groups = {}
    for row in attempts:
        for reason in row["gaps"]:
            if reason in ("failed", "cached", "pulled", "unavailable"):
                continue
            reason = reason if reason in GAPS else "other"
            gaps[reason] += 1
            samples = groups.setdefault(reason, [])
            if len(samples) < 8:
                samples.append(row["attempt"])
    operations = Counter(
        event["operation"] for row in attempts for event in chain(row["inputs"], row.get("file_events", ()))
    )
    blocked = preflight_error(report)
    if blocked:
        add("trace.preflight", "blocked", blocked)
    elif report["exit_code"]:
        add(
            "trace.build",
            "blocked",
            "The recorded build exited unsuccessfully.",
            "Check the first task error in the original build log. A build failure alone does not establish a tracer failure.",
        )
    if not attempts and not blocked:
        add(
            "trace.empty",
            "unknown",
            "No build attempt was recorded.",
            "Check project loading, worker startup and target selection.",
        )
    elif attempts and all(row["status"] in ("cached", "pulled") for row in attempts):
        add(
            "trace.cache",
            "unknown",
            "All selected attempts used existing artifacts.",
            "Record a build with fresh actions in a separate cache. Cache hits provide no file evidence.",
        )
    if report["dropped"] != 0 and not gaps["event-loss"]:
        gaps["event-loss"] = 1
    for reason in sorted(gaps):
        add(
            "trace." + reason,
            *GAPS.get(reason, ("unknown", "The trace contains an unfamiliar gap.", "Check the recorder version.")),
        )
    causes = {
        "remote-cache",
        "missing-strace-or-bind-mount",
        "missing-sandbox-strace",
        "missing-host-strace",
        "host-strace-runtime",
        "missing-bind-mount",
        "sandbox-path-unset",
    }
    if any("unavailable" in row["gaps"] and causes.isdisjoint(row["gaps"]) for row in attempts):
        add(
            "trace.unavailable",
            "unknown",
            "Tracing was unavailable without a specific cause.",
            "Run --probe and check the sandbox strace tool.",
        )
    if any(action.get("tracer") == "bundled" for row in attempts for action in row["actions"]):
        add("trace.bundled-action", "ok", "At least one local action selected the private static strace.")
    if any(action.get("tracer") == "host" for row in attempts for action in row["actions"]):
        add("trace.host-strace", "ok", "At least one local action selected the temporary host strace mount.")
    if operations:
        add("trace.matches", "ok", "The journal contains matched file or execution events.")
    if report["observer"] == "file-access" and modes["syscalls"]:
        if operations["read"] or operations["pread64"]:
            add("trace.reads", "ok", "At least one staged file read was observed.")
        else:
            add(
                "trace.reads",
                "warning",
                "No read was matched to a staged path.",
                "Check descriptor decoding with strace -y. Opens, mmap and relative paths can lack a read witness.",
            )
    affected = {
        row["attempt"]
        for row in attempts
        if {"missing-strace-or-bind-mount", "missing-sandbox-strace"}.intersection(row["gaps"])
    }
    if affected:
        if affected & staged:
            add(
                "trace.stage",
                "warning",
                "At least one affected attempt recorded a staged path ending in /strace.",
                "Check the action PATH and symlink targets. A staged path alone does not prove availability.",
            )
        else:
            add(
                "trace.stage",
                "unknown",
                "No affected attempt recorded a staged path ending in /strace.",
                "Check the automatic strace fallback with bst-doctor --probe on the worker.",
            )
    bst_version = report["bst_version"]
    return {
        "bst_version": bst_version if re.fullmatch(r"[0-9]{1,5}(?:\.[0-9]{1,5}){2}", bst_version) else "unknown",
        "observer": report["observer"],
        "exit_code": report["exit_code"],
        "dropped": report["dropped"],
        "attempts": len(attempts),
        "statuses": dict(statuses),
        "modes": dict(modes),
        "operations": dict(operations),
        "gaps": dict(gaps),
        "sample_attempts": groups,
        "staged_strace_attempts": len(staged),
    }

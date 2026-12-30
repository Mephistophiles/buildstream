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
"""Next steps for saved inputs. Never execute suggested commands or echo build options."""

import shlex
import sys

from bst_tools.core.json_input import BATCH_LIMIT

from . import syscall_coverage
from .trace import DEFAULT_LIMIT


def configure(parser):
    parser.add_argument(
        "--hints",
        choices=("auto", "always", "never"),
        default="auto",
        help="Next steps on stderr (auto for terminal sessions without explicit machine output)",
    )


def enabled(args):
    return args.hints == "always" or (args.hints == "auto" and sys.stderr.isatty() and args.format in (None, "text"))


def suggest(purpose, *argv):
    # A replay can contain arbitrary project names. Keep each command on a
    # single line and quote arguments for a POSIX shell.
    if all(arg.isprintable() for arg in argv) and sum(map(len, argv)) <= 2048:
        print(f"  {purpose}\n    {shlex.join(argv)}", file=sys.stderr)


def filename(path):
    return "./" + path if path.startswith("-") else path


def limits(args):
    return ["--max-bytes", str(args.max_bytes)] if args.max_bytes != DEFAULT_LIMIT else []


def failure(args, report, replay):
    failed = next((row for row in reversed(report["attempts"]) if row["status"] == "failed"), None)
    if report["exit_code"] == 130:
        print("  Recording interrupted. The journal may be incomplete.", file=sys.stderr)
    elif not report["attempts"] and not args.element:
        print(
            "  The run ended without a recorded attempt. Check startup and project errors on stderr.", file=sys.stderr
        )
        if args.replay:
            print("  Probe the original project in the recorder environment with the same options.", file=sys.stderr)
        else:
            print(f"  Recorder Python {ascii(sys.executable)} needs the project plugins.", file=sys.stderr)
            if args.option or args.config:
                print("  Repeat project options and use the same BuildStream configuration.", file=sys.stderr)
        project = ["-C", filename(args.directory)] if args.directory else []
        targets = report.get("targets") or args.targets
        if targets:
            target = targets[0]
            probe = ["--probe-project=" + target] if target.startswith("-") else ["--probe-project", target]
            suggest("Check project loading and plugins for a trusted target", "bst-doctor", *project, *probe, "--check")
    elif not failed:
        print("  No failed element in this selection. Check the original BuildStream stderr.", file=sys.stderr)
    else:
        name = failed["element"]
        if "cached-failure" in failed["gaps"]:
            print("  BuildStream reused a failed artifact. Use --retry-failed for a fresh attempt.", file=sys.stderr)
        elif "missing-command" in failed["gaps"]:
            print("  A command was missing in the sandbox. Check the staged build tools.", file=sys.stderr)
        elif "sandbox-command-failed" in failed["gaps"]:
            print("  A sandbox command failed. Look for the first error in the task log.", file=sys.stderr)
        if any(action["mode"] == "syscalls" for action in failed["actions"]):
            print("  strace was active. Compare with a fresh build without the observer.", file=sys.stderr)
        # Use the same project when known. A journal intentionally omits
        # configuration, project options and the raw failing command.
        project = ["-C", filename(args.directory)] if args.directory else []
        config = ["--config", filename(args.config)] if args.config else []
        if args.option or args.replay:
            print("  Use the original project and build options for live queries.", file=sys.stderr)
        suggest("Read the task log if cached", "bst", "--strict", *project, *config, "artifact", "log", "--", name)
        if not config:
            suggest("Inspect the resolved build and install commands", "bst-inputs", *project, "--", name)
        if replay and not args.element:
            suggest("Inspect this attempt offline", *replay, "--element=" + name, "--json")
        return
    if replay and args.output:
        suggest("Inspect the saved journal offline", *replay, "--json")


def coverage(report):
    """Explain gaps even when other attempts in this run have file witnesses."""
    gaps = {gap for row in report["attempts"] for gap in row["gaps"]}
    if "event-loss" in gaps and report.get("dropped") is None:
        print("  The journal lacks final statistics. Event loss is unknown.", file=sys.stderr)
    elif report.get("dropped"):
        print("  Events were lost. Increase --max-bytes on the next recording.", file=sys.stderr)
    if gaps.intersection({"unresolved-syscalls", "missing-syscall-summary"}):
        print("  Syscall gaps can hide input use. Affected attempts cannot justify build role removals.", file=sys.stderr)
    if "remote-cache" in gaps or "remote" in gaps:
        print("  Remote execution or cache access prevented local tracing. Check the worker logs.", file=sys.stderr)
    specific = {
        "missing-bind-mount": "BuildBox does not advertise bind-mount. Check the selected buildbox-run with bst-doctor.",
        "missing-sandbox-strace": "strace was not found on the sandbox PATH. Check the host fallback with bst-doctor --probe.",
        "missing-host-strace": "Update bst-tools with the pipx installer or install system strace.",
        "host-strace-runtime": "Check executable temporary storage and any system tracer dependencies.",
        "sandbox-path-unset": "Set PATH in the sandbox so BuildStream can find strace.",
        "buildbox-run-failed": "BuildBox failed with the observer requested. Inspect stderr or run bst-doctor --probe.",
        "trace-fifo-failed": "Cannot create or open the trace FIFO. Check temporary directory permissions.",
    }
    for reason, message in specific.items():
        if reason in gaps:
            print("  " + message, file=sys.stderr)
    if "missing-strace-or-bind-mount" in gaps or (
        "unavailable" in gaps and "remote-cache" not in gaps and not gaps.intersection(specific)
    ):
        print(
            "  Tracing unavailable. Stage strace in the sandbox and check BuildBox bind-mount support.", file=sys.stderr
        )
    if "hooks" in gaps:
        print(
            "  Hooks record staging only. Use --file-access on a fresh local build with sandbox, bundled or system strace.", file=sys.stderr
        )
    if not report["exit_code"] and not report.get("dropped"):
        if not report["attempts"]:
            print("  No attempts recorded. Check target selection and BuildStream output.", file=sys.stderr)
        elif all(row["status"] in ("cached", "pulled") for row in report["attempts"]):
            print("  No fresh build observed. Cache hits cannot show which files were used.", file=sys.stderr)
        elif not gaps.intersection({"hooks", "remote", "remote-cache", "unavailable", "missing-strace-or-bind-mount"}):
            if all(row["coverage"] == "unknown" for row in report["attempts"]):
                print(
                    "  No file observations. Check action modes and coverage gaps before reviewing usage.",
                    file=sys.stderr,
                )


def trace(args, report):
    if not enabled(args):
        return
    source = args.output if args.output is not None else args.replay
    saved = source != "-"
    replay = ["bst-trace", "--replay", filename(source), *limits(args)] if saved else []
    if args.replay:
        print("Offline replay. No build ran during this command.", file=sys.stderr)
    print("Next steps", file=sys.stderr)
    coverage(report)
    if saved and any(
        set(row["gaps"])
        & {
            "unavailable",
            "missing-strace-or-bind-mount",
            "missing-bind-mount",
            "missing-sandbox-strace",
            "missing-host-strace",
            "host-strace-runtime",
            "buildbox-run-failed",
            "trace-fifo-failed",
            "sandbox-path-unset",
            "remote",
            "no-matched-syscalls",
        }
        for row in report["attempts"]
    ):
        suggest(
            "Create a shareable diagnostic summary", "bst-doctor", "--trace", filename(source), *limits(args), "--json"
        )
    if report["exit_code"]:
        failure(args, report, replay)
        return
    attempts = report["attempts"]
    if not saved:
        print("  Save the original JSON Lines input to a file to run bst-usage.", file=sys.stderr)
        return
    if args.output:
        suggest("Replay without building", *replay)
    if attempts:
        usage = ["bst-usage", filename(source), *limits(args)]
        if args.element:
            usage.append("--consumer=" + args.element)
        if args.snapshot and args.snapshot != "-":
            usage.extend(["--snapshot", filename(args.snapshot)])
        suggest("Review providers and coverage", *usage)
        _owner_queries(args, report, filename(source))
    if not args.element:
        focus = next((row for row in attempts if row["staged"]), None)
        if focus:
            suggest("Inspect staged paths and file observations", *replay, "--element=" + focus["element"], "--json")


def _owner_queries(args, report, trace_path):
    snapshot = ["--snapshot", filename(args.snapshot)] if args.snapshot and args.snapshot != "-" else []
    seen = set()
    for item in report["attempts"]:
        consumer = item["element"]
        for path in item.get("owner_candidates", {}):
            if (consumer, path) in seen:
                continue
            seen.add((consumer, path))
            suggest(
                "Inspect all staged owners for this path",
                "bst-usage",
                trace_path,
                *snapshot,
                *limits(args),
                "--consumer=" + consumer,
                "--file",
                path,
            )
            if len(seen) == 3:
                return


def usage(args, report):
    if not enabled(args):
        return
    print("Next steps", file=sys.stderr)
    coverage(report)
    if args.trace == "-":
        print("  Save the original JSON Lines input before replaying it with bst-trace --replay.", file=sys.stderr)
        return
    trace_path = filename(args.trace)
    suggest(
        "Inspect original attempts and gaps",
        "bst-trace",
        "--replay",
        trace_path,
        *limits(args),
        *(["--element=" + args.consumer] if args.consumer else []),
    )
    if not args.file or args.provider or args.only_unobserved:
        _owner_queries(args, report, trace_path)
    if report["exit_code"] or report["dropped"] != 0:
        print("  Incomplete build evidence. Do not infer unused dependencies.", file=sys.stderr)
        return
    blocked = {item["element"] for item in report["attempts"] if syscall_coverage.blocker(item)}
    candidate = next(
        (
            item["element"]
            for item in report["attempts"]
            if item["element"] not in blocked
            and any(row["status"] == "unobserved" and "build" in row["roles"] for row in item["dependencies"])
        ),
        None,
    )
    if not args.snapshot:
        if not args.only_unobserved and any(
            row["status"] == "unobserved" for item in report["attempts"] for row in item["dependencies"]
        ):
            suggest(
                "Review all staged providers without a witness",
                "bst-usage",
                trace_path,
                *limits(args),
                "--only-unobserved",
            )
        print(
            "  Add --snapshot FILE from the same strict build inputs to see direct dependency roles.", file=sys.stderr
        )
    elif candidate and args.snapshot != "-":
        suggest(
            "Simulate unobserved build roles for this consumer without editing YAML",
            "bst-impact",
            "--snapshot",
            filename(args.snapshot),
            "--suggest-build=" + candidate,
            "--trace",
            trace_path,
            *limits(args),
            *(["--max-total-bytes", str(args.max_bytes)] if args.max_bytes > BATCH_LIMIT else []),
        )


def snapshot(args, graph):
    if not enabled(args):
        return
    if args.output == "-":
        print("Save the snapshot with -o FILE to reuse it offline with bst-print --snapshot FILE.", file=sys.stderr)
        return
    path = filename(args.output)
    print("Next steps", file=sys.stderr)
    suggest("Print the saved graph offline", "bst-print", "--snapshot", path)
    if graph.cache_state is not None:
        suggest("Estimate pending builds from saved cache state", "bst-plan", "--snapshot", path)
    else:
        suggest("Rank rebuild costs", "bst-optimize", "--snapshot", path)
    targets = set(graph.targets)
    dependency = next((child for parent, child in graph.edges if parent in targets), None)
    if dependency:
        suggest("Explain a dependency of the saved targets", "bst-why", "--snapshot", path, "--", dependency)

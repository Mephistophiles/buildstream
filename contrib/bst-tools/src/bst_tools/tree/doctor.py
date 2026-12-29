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
"""Diagnose bst-tools without returning host paths, project data or raw tool output."""

import json
import os
import platform
import re
import shutil
import socket
import sys
import tempfile
from importlib.metadata import PackageNotFoundError, version
from importlib.util import find_spec
from pathlib import Path

from bst_tools.core import cli
from bst_tools.core.cli import positive_float, positive_int
from bst_tools.core.process import CommandRunner
from bst_tools.core.runtime import resolve_bst

from . import doctor_probe, doctor_project, doctor_trace
from .cli_common import command
from .plugin_profile import read_profile
from .trace import DEFAULT_LIMIT, LIVE_BST_VERSION
from .trace_host import bundled_strace, system_strace


def configure(parser):
    parser.description = "Check bst-tools features and explain trace failures. No project build runs by default."
    parser.add_argument("--trace", metavar="JSONL", help="Summarize a private bst-trace journal (- for stdin)")
    parser.add_argument("--element", help="Select one exact element in --trace without printing its name")
    parser.add_argument("--log", metavar="FILE", help="Look for known error markers in local stderr (- for stdin)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--probe", action="store_true", help="Test --file-access on a disposable local project with private cache"
    )
    mode.add_argument(
        "--probe-project", metavar="TARGET",
        help="Load a trusted target via bst show in the live and recorder environments. May execute plugin code.",
    )
    cli.project_options(parser, output_file=True)
    parser.add_argument("--plugins", metavar="FILE", help="Check pinned plugin distributions in bst-tools without installing")
    mode.add_argument("--offline", action="store_true", help="Analyze supplied evidence only, without host checks")
    parser.add_argument(
        "--timeout", type=positive_float, default=60, help="Timeout per probe subprocess in seconds (default 60)"
    )
    parser.add_argument(
        "--max-bytes",
        type=positive_int,
        default=DEFAULT_LIMIT,
        help="Trace or log byte limit per input (default 64 MiB)",
    )
    parser.add_argument(
        "-o", "--output", "--report", metavar="FILE", help="Write a new private JSON report, never overwrite"
    )
    parser.add_argument("--check", action="store_true", help="Exit 1 for blocked or inconclusive requested checks")
    cli.output_options(parser)


def _version(package):
    try:
        value = version(package)
    except PackageNotFoundError:
        return None
    # Ignore local version tags, which may contain a project name or revision.
    match = re.match(r"\d{1,5}(?:\.\d{1,5}){0,3}", value)
    return match[0] if match else "unknown"


def _temp_checks(add):
    try:
        with tempfile.TemporaryDirectory(prefix="bst-doctor-") as directory:
            fifo = Path(directory) / "events"
            try:
                os.mkfifo(fifo, 0o600)
                fd = os.open(fifo, os.O_RDWR | os.O_NONBLOCK)
                os.close(fd)
                add("trace.fifo", "ok", "The temporary filesystem supports a private FIFO.")
            except (OSError, AttributeError):
                add(
                    "trace.fifo",
                    "blocked",
                    "Cannot open a private FIFO.",
                    "Check TMPDIR permissions and support for named pipes.",
                )
            try:
                with socket.socket(socket.AF_UNIX) as sock:
                    sock.bind(str(Path(directory) / "socket"))
                add("trace.socket", "ok", "A local Unix socket could be bound.")
            except (OSError, AttributeError):
                add(
                    "trace.socket",
                    "blocked",
                    "The Unix socket test failed.",
                    "Check worker restrictions and TMPDIR permissions or length. BuildStream needs local IPC.",
                )
    except OSError:
        add(
            "trace.temp",
            "blocked",
            "Cannot use a private temporary directory.",
            "Check TMPDIR permissions and free space.",
        )


def _live_bst(add, versions, timeout):
    versions["bst"] = None
    try:
        runtime = resolve_bst()
    except ValueError as error:
        add("host.bst", "warning", str(error), "Check BST_TOOLS_BST, PATH and the trace extra.")
        return

    # Limit diagnostics to the selection source and numeric release. A wrapper
    # can print arbitrary project names, paths and secrets on either stream.
    detail = f"Live queries use bst ({runtime.source})."
    try:
        result = CommandRunner()([runtime.executable, "--version"], timeout=min(10, timeout), limit=4096, cwd=sys.prefix)
        if not (result.returncode or result.truncated or result.timed_out):
            match = re.fullmatch(
                r"(?:(?:bst|BuildStream) )?([0-9]{1,5}(?:\.[0-9]{1,5}){1,3})(?:\+[a-zA-Z0-9_.-]+)?",
                result.stdout.strip(),
            )
            if match:
                versions["bst"] = match[1]
    except OSError:
        pass
    if not versions["bst"]:
        add("host.bst", "warning", detail + " Cannot verify the version.", "Check the selected bst --version.")
    elif versions["bst"] != LIVE_BST_VERSION:
        add(
            "host.bst",
            "warning",
            detail + f" Version differs from the recorder pin {LIVE_BST_VERSION}.",
            "Use BST_TOOLS_BST=private with the trace extra to align versions.",
        )
    else:
        add("host.bst", "ok", detail + " Version matches the recorder pin.")
    return runtime


def host(add, versions, timeout, args):
    add("offline", "ok", "Snapshot queries, SBOM inventory, release checks and trace replay use the base wheel.")
    for name, packages, feature in [
        ("cas", [("protobuf", "google.protobuf")], "CAS index and local artifact readers"),
        ("elf", [("pyelftools", "elftools")], "ELF dependency analysis"),
        ("tui", [("textual", "textual"), ("rich", "rich")], "Interactive browser and review"),
    ]:
        available = True
        for dist, module in packages:
            versions[dist] = _version(dist)
            try:
                available &= versions[dist] is not None and find_spec(module) is not None
            except (ImportError, ValueError):
                available = False
        if available:
            add(name, "ok", feature + " dependencies found.")
        else:
            add(
                name,
                "warning",
                feature + " dependencies missing.",
                f"Install bst-tools[{name}] in this environment if needed.",
            )
    if sys.platform == "linux":
        scope = doctor_probe.yama_scope()
        if scope is None:
            add("trace.yama", "unknown", "Cannot read kernel.yama.ptrace_scope.")
        else:
            add("trace.yama", "ok", f"kernel.yama.ptrace_scope={scope}. Use --probe to test actual permission.")
    runtime = _live_bst(add, versions, timeout)
    expected = read_profile(args.plugins) if args.plugins else {}
    doctor_project.plugins(add, versions, expected, show_names=bool(expected or args.probe_project))
    for tool, feature in [
        ("rg", "Text search"),
        ("abidiff", "ABI comparisons"),
        ("bloaty", "Binary size analysis"),
        ("diffoscope", "Detailed artifact comparisons"),
        ("bwrap", "Local Bubblewrap sandbox"),
    ]:
        if shutil.which(tool):
            add("host." + tool, "ok", feature + " executable found on PATH.")
        else:
            add("host." + tool, "warning", feature + " executable not found on PATH.", f"Install {tool} or check PATH if needed.")
    if bundled_strace():
        versions["bst-tools-strace"] = _version("bst-tools-strace")
        add("trace.bundled-strace", "ok", "Private static strace found. Use --probe to test the mount.")
    elif system_strace():
        add("host.strace", "ok", "System strace found for the automatic fallback. Use --probe to test it.")
    else:
        add(
            "host.strace",
            "warning",
            "No private or system strace for the automatic fallback.",
            "Run ./contrib/install-bst-tools.sh --force or install the system strace package.",
        )
    from .adapter import provenance_launcher

    launcher = provenance_launcher()
    if launcher and os.access(launcher, os.X_OK):
        add("provenance", "ok", "Found the private YAML history launcher.")
    else:
        add(
            "provenance",
            "skipped",
            "No private history launcher detected. bst-origin falls back to bst.",
            "Use the --provenance installer option if your bst lacks YAML provenance.",
        )
    from bst_tools.cas.config import cas_directory

    try:
        cache = Path(cas_directory())
        if cache.is_dir() and os.access(cache, os.R_OK | os.X_OK):
            add("cas.directory", "ok", "The configured local CAS directory is accessible.")
        else:
            add(
                "cas.directory",
                "warning",
                "The local CAS directory is missing or inaccessible.",
                "Check the BuildStream cache location and BST_CAS_DIRECTORY.",
            )
    except (ValueError, OSError, RuntimeError):
        add(
            "cas.directory",
            "warning",
            "Local CAS discovery failed.",
            "Check cachedir in the BuildStream configuration.",
        )
    trace_path = shutil.which("bst-trace")
    if trace_path and Path(trace_path).resolve().parent != Path(sys.argv[0]).resolve().parent:
        add(
            "trace.path",
            "warning",
            "bst-trace on PATH is in a different directory from bst-doctor.",
            "Run both commands from the same bst-tools installation to compare their environments.",
        )
    versions["BuildStream"] = _version("BuildStream")
    try:
        pinned = version("BuildStream") == LIVE_BST_VERSION
    except PackageNotFoundError:
        pinned = False
    if args.probe_project is not None:
        doctor_project.probe(add, args, runtime, recorder=pinned and sys.platform == "linux")
    if sys.platform != "linux":
        add(
            "trace.platform",
            "blocked",
            "Live tracing requires Linux.",
            "Run on the Linux build host or use offline replay.",
        )
        return False
    _temp_checks(add)
    if not pinned:
        add(
            "trace.adapter",
            "blocked",
            f"Live tracing requires BuildStream {LIVE_BST_VERSION} in the bst-tools environment.",
            "Install bst-tools[trace] or update via ./contrib/install-bst-tools.sh --force --trace. A separate bst on PATH is insufficient.",
        )
        return False
    return doctor_probe.capabilities(add, versions, min(10, timeout))


def diagnose(args):
    if args.max_bytes >= sys.maxsize or args.timeout > 3600:
        raise ValueError("Invalid byte limit or --timeout above 3600 seconds")
    if (args.directory is not None or args.option) and args.probe_project is None:
        raise ValueError("-C and --option require --probe-project TARGET")
    if args.plugins is not None and (args.offline or not args.plugins):
        raise ValueError("--plugins requires a profile and host checks")
    if args.element is not None and (not args.trace or not args.element):
        raise ValueError("--element requires a trace and a nonempty element name")
    if args.trace == args.log == "-":
        raise ValueError("Only one input may read stdin")
    if args.offline and not (args.trace or args.log):
        raise ValueError("--offline requires --trace or --log")
    checks = []
    versions = {"bst-tools": _version("bst-tools"), "python": platform.python_version()}

    def add(name, status, detail, action=None):
        checks.append({"id": name, "status": status, "detail": detail, "action": action})

    journal = None
    invalid = False
    if args.trace is not None:
        try:
            journal = doctor_trace.journal(add, args.trace, args.element, args.max_bytes)
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            invalid = True
            add("trace.input", "blocked", *doctor_trace.input_error(error))
    if args.log is not None:
        try:
            with doctor_trace.open_input(args.log) as stream:
                doctor_trace.read_log(add, stream, args.max_bytes)
        except (OSError, ValueError, OverflowError):
            invalid = True
            add("log.input", "blocked", "Cannot read the supplied log.", "Check file access and --max-bytes.")
    if not args.offline:
        runner = host(add, versions, args.timeout, args)
        if args.probe:
            preflight = {"trace.temp", "trace.fifo", "trace.socket"}
            if runner and not any(c["id"] in preflight and c["status"] == "blocked" for c in checks):
                try:
                    doctor_probe.probe(add, args.timeout)
                except (OSError, ValueError):
                    add(
                        "probe.run",
                        "blocked",
                        "Cannot start the isolated test.",
                        "Check local process and temporary file permissions.",
                    )
            else:
                add("probe.run", "skipped", "A local prerequisite failed.", "Resolve the blocked host checks first.")
        else:
            add(
                "probe.run",
                "skipped",
                "Runtime mount permissions and staged file reads were not tested.",
                "Use --probe for a disposable local build. Use --trace for evidence from your actual project.",
            )
        for role in doctor_probe.ROLES:
            name = f"probe.{role}-cap"
            if not any(check["id"] == name for check in checks):
                add(
                    name,
                    "unknown" if args.probe else "skipped",
                    f"Effective CAP_SYS_PTRACE for the {role} in the probe shell's user namespace is unknown.",
                    "Use --probe. The test needs readable process status and namespace information.",
                )
    machine = platform.machine().lower()
    result = {
        "format_version": 1,
        "query": "doctor",
        "versions": versions,
        "platform": {
            "os": sys.platform,
            "arch": machine
            if machine in ("amd64", "x86_64", "aarch64", "arm64", "i686", "riscv64", "ppc64le", "s390x")
            else "other",
        },
        "offline": args.offline,
        "probe_requested": args.probe,
        "checks": checks,
        "journal": journal,
    }
    # A target-only check should work on workers without syscall tracing.
    project_only = (args.probe_project or args.plugins) and not (args.probe or args.log or args.trace)
    inconclusive = any(
        c["status"] in ("blocked", "unknown")
        or (
            c["status"] == "warning"
            and c["id"].startswith(("trace.", "log."))
            and c["id"] != "trace.unresolved-syscalls"
        )
        for c in checks
        if not project_only or c["id"].startswith(("project.", "plugins."))
    )
    status = 2 if invalid else int(args.check and inconclusive)
    return result, status


def render(result):
    lines = ["bst-doctor   " + "   ".join(f"{k} {v or 'missing'}" for k, v in result["versions"].items())]
    journal = result["journal"]
    if journal:
        lines.append(f"Trace   {journal['observer']}   exit {journal['exit_code']}   {journal['attempts']} attempts")
        lines.append("Actions   " + json.dumps(journal["modes"], sort_keys=True))
    for item in result["checks"]:
        lines.append(f"{item['status'].upper():8} {item['id']}   {item['detail']}")
        if item["action"]:
            lines.append("         " + item["action"])
    return "\n".join(lines)


def run(args):
    result, status = diagnose(args)
    raw = json.dumps(result, sort_keys=True, indent=2) + "\n"
    if args.output is not None and args.output != "-":
        fd = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(raw)
        print("Saved private JSON report. Review it before sharing.", file=sys.stderr)
    elif args.format == "json" or args.output == "-":
        sys.stdout.write(raw)
    else:
        print(render(result))
    return status


def main(argv=None):
    return command("bst-doctor", configure, run, argv)

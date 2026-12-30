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
"""Record a local build or inspect a saved trace without importing BuildStream."""

import json
import os
import signal
import subprocess
import sys
import uuid
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from bst_tools.core import cli
from bst_tools.core.cli import positive_int

from . import hints, syscall_coverage
from .cli_common import command
from .live_context import plugin_digest, project_name
from .model import read_snapshot
from .trace_context import context
from .trace import DEFAULT_LIMIT, LIVE_BST_VERSION, RECORD_LIMIT, RESERVE, encode, preflight_error, render, replay


def configure(parser):
    parser.description = "Record a real strict bst build (including install commands), or replay a journal offline."
    parser.epilog += (
        "\n\nReview staged providers offline with bst-usage ../run.jsonl. "
        "For a cached failure, inspect bst --strict artifact log app.bst."
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("-o", "--output", metavar="FILE", help="Build and save a new trace (never overwrite)")
    source.add_argument("--replay", metavar="FILE", help="Read a trace without building (- for stdin)")
    parser.add_argument("targets", nargs="*", metavar="TARGET")
    cli.project_options(parser, output_file=True)
    parser.add_argument("--config", help="BuildStream user configuration")
    cli.dependency_option(parser, None, help="Dependency selection for bst build")
    parser.add_argument("--retry-failed", action="store_true", help="Retry cached build failures during recording")
    parser.add_argument(
        "--error-lines",
        type=positive_int,
        metavar="N",
        help="Show the last N task log lines on build failure (stderr only)",
    )
    parser.add_argument("--syscalls", action="store_true", help="Trace local BuildBox actions with strace")
    parser.add_argument(
        "--no-host-strace",
        action="store_true",
        help="Require staged strace for project actions. The private permission test still needs a trusted tracer.",
    )
    parser.add_argument(
        "--file-access", action="store_true", help="Include local syscall tracing, reads and metadata checks"
    )
    parser.add_argument("--element", help="Replay only this exact element name")
    parser.add_argument("--snapshot", help="Check replayed keys against a strict snapshot")
    parser.add_argument(
        "--max-bytes", type=positive_int, default=DEFAULT_LIMIT, help="Trace size limit (default 64 MiB)"
    )
    cli.output_options(parser)
    hints.configure(parser)


def build_command(args):
    argv = ["--no-colors", "--no-interactive", "--strict"]
    if args.error_lines:
        argv.extend(["--error-lines", str(args.error_lines)])
    if args.directory:
        argv.extend(["-C", args.directory])
    if args.config:
        argv.extend(["--config", args.config])
    for key, value in args.option:
        argv.extend(["--option", key, value])
    argv.append("build")
    if args.retry_failed:
        argv.append("--retry-failed")
    if args.deps:
        argv.extend(["--deps", args.deps])
    return [*argv, "--", *args.targets]


def record(args):
    if not args.targets or args.output == "-" or args.snapshot or args.element:
        raise ValueError("Supply build targets and a new --output file. --snapshot and --element require --replay")
    if args.no_host_strace and not (args.syscalls or args.file_access):
        raise ValueError("--no-host-strace requires --syscalls or --file-access")
    if not sys.platform.startswith("linux"):
        raise ValueError("Live traces require Linux")
    try:
        bst_version = version("BuildStream")
    except PackageNotFoundError as exc:
        raise ValueError("Install the trace extra bst-tools[trace] in the bst-trace environment") from exc
    if bst_version != LIVE_BST_VERSION:
        raise ValueError(f"The live adapter requires BuildStream {LIVE_BST_VERSION} in the bst-trace environment")
    header = encode(
        {
            "kind": "run",
            "format_version": 1,
            "run_id": uuid.uuid4().hex,
            "bst_version": bst_version,
            "context": context(project_name(args.directory), dict(args.option), plugin_digest()),
            "targets": args.targets,
            "syscalls": args.syscalls or args.file_access,
            **({"syscall_coverage_version": syscall_coverage.VERSION} if args.syscalls or args.file_access else {}),
            "observer": "file-access" if args.file_access else "basic",
        }
    )
    remaining = args.max_bytes - len(header) - RESERVE
    if remaining < 0 or len(header) > RECORD_LIMIT:
        raise ValueError("Trace header exceeds size limit")
    fd = os.open(args.output, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
    with os.fdopen(fd, "w+b", buffering=0) as stream:
        stream.write(header)
        argv = [
            sys.executable,
            str(Path(__file__).with_name("trace_backend.py")),
            str(fd),
            str(remaining),
            "file-access" if args.file_access else "syscalls" if args.syscalls else "hooks",
            "staged" if args.no_host_strace else "auto",
            *build_command(args),
        ]
        if hints.enabled(args):
            print(
                "bst-trace: starting a strict bst build. Project build and install commands may run.", file=sys.stderr
            )
        # The worker inherits the terminal and receives Ctrl-C in the foreground group.
        with subprocess.Popen(argv, pass_fds=(fd,), stdout=sys.stderr) as child:
            try:
                code = child.wait()
                code = code if code >= 0 else 128 - code
            except KeyboardInterrupt:
                if child.poll() is None:
                    child.send_signal(signal.SIGINT)
                    try:
                        child.wait(timeout=15)
                    except subprocess.TimeoutExpired:
                        child.kill()
                code = 130
        stream.write(encode({"kind": "end", "exit_code": code}))
        stream.seek(0)
        return replay(stream, limit=args.max_bytes)


def run(args):
    if args.replay is not None:
        if (
            args.targets
            or args.directory
            or args.option
            or args.config
            or args.deps
            or args.error_lines
            or args.retry_failed
            or args.syscalls
            or args.file_access
            or args.no_host_strace
        ):
            raise ValueError("Replay cannot use targets or build options")
        if args.snapshot == args.replay == "-":
            raise ValueError("Only one input may read stdin")
        graph = read_snapshot(args.snapshot, level="graph") if args.snapshot else None
        options = {"graph": graph, "element": args.element, "limit": args.max_bytes}
        if args.replay == "-":
            result = replay(sys.stdin.buffer, **options)
        else:
            with open(args.replay, "rb") as stream:
                result = replay(stream, **options)
    else:
        result = record(args)
    print(json.dumps(result, indent=2, sort_keys=True) if args.format == "json" else render(result))
    if error := preflight_error(result):
        if args.format == "json" and args.output:
            print("bst-trace: " + error, file=sys.stderr)
    else:
        hints.trace(args, result)
    return result["exit_code"] if args.output else 0


def main(argv=None):
    return command("bst-trace", configure, run, argv, intermixed=True)

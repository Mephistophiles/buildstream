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
"""Launch the lazy dependency browser for projects and snapshots."""

import sys

from bst_tools.core import cli
from bst_tools.core.cli import require_tui
from bst_tools.core.runtime import resolve_bst
from bst_tools.core.process import CliRunner

from .adapter import capture
from .cli_common import command, project_limits
from .inspection import ProjectInspector
from .model import read_snapshot
from .traversal import SCOPES


def configure_browse(parser):
    parser.description = "Browse a live BuildStream project or a saved snapshot in a terminal."
    parser.add_argument("targets", nargs="*", metavar="TARGET", help="Explicit element names for a live project")
    cli.project_options(parser)
    parser.set_defaults(program=parser.prog)
    parser.add_argument("--scope", choices=SCOPES, default="all", help="Initial dependency scope")
    project_limits(parser)
    parser.add_argument("--snapshot", metavar="FILE", help="Browse a saved graph without bst or live inspection")


def run_browse(args):
    if args.snapshot == "-":
        raise ValueError("Interactive browsing needs a snapshot file. Use bst-print --snapshot - for stdin.")
    if args.snapshot and (args.targets or args.directory or args.option):
        raise ValueError("--snapshot cannot be combined with project arguments")
    if not args.snapshot and not args.targets:
        raise ValueError("browse requires targets or --snapshot")
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise ValueError("browse requires a terminal (TTY); use bst-print for noninteractive use")
    require_tui("bst-tools")
    from .tui import Explorer

    runtime = None if args.snapshot else resolve_bst()
    runner = CliRunner(args.timeout, args.output_limit, quiet=True)

    def inspector_factory():
        inspection_runner = CliRunner(args.timeout, args.output_limit, quiet=True)
        return ProjectInspector(
            args.directory, args.option, run=inspection_runner, cancel=inspection_runner.cancel, runtime=runtime
        )

    try:
        if args.snapshot:
            app = Explorer(graph=read_snapshot(args.snapshot), scope=args.scope)
        else:
            app = Explorer(
                scope=args.scope,
                loader=lambda: capture(args.targets, args.directory, args.option, run=runner, runtime=runtime),
                cancel_loader=runner.cancel,
                inspector_factory=inspector_factory,
            )
        app.title = args.program
        code = app.run() or 0
        if getattr(app, "load_error", None):
            print(f"{args.program}: {app.load_error}", file=sys.stderr)
        return code
    finally:
        runner.cancel()
        for diagnostic in runner.diagnostics:
            print(diagnostic, file=sys.stderr)


def main(argv=None):
    return command("bst-browse", configure_browse, run_browse, argv, intermixed=True)

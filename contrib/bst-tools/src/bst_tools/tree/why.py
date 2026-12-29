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
"""Explain dependency membership with root-relative evidence."""

import json

from bst_tools.core import cli

from .adapter import capture
from .cli_common import capture_limits, command
from .graph_render import render_why as render
from .graph_why import explain_why
from .model import read_snapshot
from .traversal import SCOPES


def configure(parser):
    parser.description = "Show dependency roles, shortest paths and introducing declarations."
    parser.add_argument(
        "names", metavar="ELEMENT", nargs="+", help="TARGET ELEMENT, or ELEMENT with --target or --snapshot"
    )
    parser.add_argument("--target", action="append", help="Exact root to inspect, repeatable")
    parser.add_argument("--snapshot", metavar="FILE", help="Use a saved graph (- for stdin)")
    parser.add_argument("--scope", choices=SCOPES, default="all")
    parser.add_argument(
        "--provenance", action="store_true", help="Capture live YAML locations with the private backend"
    )
    cli.project_options(parser)
    capture_limits(parser)
    cli.output_options(parser)


def run(args):
    if len(args.names) > 2 or (len(args.names) == 2 and args.target):
        raise ValueError("Use TARGET ELEMENT or ELEMENT with repeatable --target")
    targets = args.names[:-1] or args.target
    if args.snapshot:
        if args.directory or args.option or args.provenance:
            raise ValueError("--snapshot uses captured data only. Omit -C, project options and --provenance.")
        graph = read_snapshot(args.snapshot)
    else:
        if not targets:
            raise ValueError("Live queries require a target")
        graph = capture(
            targets,
            args.directory,
            args.option,
            provenance=args.provenance,
            timeout=args.timeout,
            output_limit=args.output_limit,
        )
        targets = graph.targets
    report = explain_why(graph, args.names[-1], targets=targets, scope=args.scope)
    print(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) if args.format == "json" else render(report)
    )
    return 0 if any(row["reachable"] for row in report["targets"]) else 1


def main(argv=None):
    return command("bst-why", configure, run, argv, intermixed=True)

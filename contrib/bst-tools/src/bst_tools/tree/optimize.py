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
"""Command arguments, input selection and exit status for bst-optimize."""

import json

from bst_tools.core import cli
from bst_tools.core.cli import positive_int

from . import usage_options
from .adapter import capture
from .build_history import read_history
from .cli_common import command, project_arguments
from .model import read_snapshot
from .optimization import optimize
from .optimize_render import render, render_series
from .trends import trends


def configure(parser):
    parser.description = "Rank dependency costs and simulate edits without changing YAML or artifacts."
    parser.add_argument("targets", nargs="*", metavar="TARGET")
    parser.add_argument("--target", action="append", default=[], help="Select an exact root (repeatable)")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--snapshot", metavar="FILE", help="Read a graph offline (- for stdin)")
    source.add_argument("--series", nargs="+", metavar="FILE", help="Compare consecutive snapshots, oldest first")
    usage_options.trace_argument(parser)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--suggest", action="store_true", help="Suggest edits preserving all dependency roles")
    mode.add_argument(
        "--suggest-build", metavar="CONSUMER", help="Review dropping direct build inputs of one consumer"
    )
    parser.add_argument(
        "--provenance", action="store_true", help="Capture live YAML locations with the private backend"
    )
    parser.add_argument(
        "--days", type=positive_int, help="Look back N days from the last YYYY-MM-DD-prefixed snapshot"
    )
    parser.add_argument("--build-history", metavar="FILE", help="Use successful job medians for cost estimates")
    parser.add_argument("--explain", metavar="ELEMENT", help="List rebuild candidates for a key change")
    count = parser.add_mutually_exclusive_group()
    count.add_argument(
        "--top",
        type=positive_int,
        default=10,
        help="Maximum rows per section and edits per suggested batch (default: 10)",
    )
    count.add_argument("--all", action="store_true", help="Include every row")
    parser.add_argument("--remove", action="append", default=[], metavar="ELEMENT")
    parser.add_argument("--remove-edge", action="append", default=[], nargs=2, metavar=("FROM", "TO"))
    parser.add_argument("--remove-role", action="append", default=[], nargs=3, metavar=("FROM", "TO", "ROLE"))
    parser.add_argument("-j", "--jobs", type=positive_int, help="Compare parallel schedules for the combined edit")
    cli.check_argument(parser, "potentially redundant roles")
    project_arguments(parser)


def run(args):
    limits = usage_options.review_limits(args)
    if args.trace:
        usage_options.validate_trace_options(args)
    targets = list(dict.fromkeys(args.targets + args.target))
    if (args.snapshot or args.series) and (args.directory or args.option):
        raise ValueError("Offline inputs cannot be combined with live project options")
    if args.provenance and (args.series or args.snapshot):
        raise ValueError("--provenance requires a live project")
    if (args.suggest or args.suggest_build is not None) and args.series:
        raise ValueError("Suggestions require a single graph")
    if args.days is not None and not args.series:
        raise ValueError("--days requires --series")
    options = {
        "history": read_history(args.build_history) if args.build_history else None,
        "limit": None if args.all else args.top,
        "explain": args.explain,
        "remove": args.remove,
        "remove_edges": args.remove_edge,
        "remove_roles": args.remove_role,
    }
    if args.series:
        if args.check or args.jobs:
            raise ValueError("--check and --jobs apply to single graphs only")
        report = trends(args.series, targets, days=args.days, **options)
        display = render_series
    else:
        if args.snapshot:
            graph = read_snapshot(args.snapshot)
        else:
            if not targets:
                raise ValueError("Supply a target, --snapshot or --series")
            graph = capture(
                targets,
                args.directory,
                args.option,
                timeout=args.timeout,
                output_limit=args.output_limit,
                provenance=args.provenance,
            )
        report = optimize(
            graph,
            targets if args.snapshot else None,
            jobs=args.jobs,
            suggest=args.suggest,
            suggest_build=args.suggest_build,
            traces=usage_options.streams(args.trace) if args.trace else None,
            **limits,
            **options,
        )
        display = render
    print(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) if args.format == "json" else display(report)
    )
    return cli.check_status(args, lambda: report["summary"]["redundant_roles"])


def main(argv=None):
    return command("bst-optimize", configure, run, argv, intermixed=True)

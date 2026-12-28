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
"""Command-line interface for live plans, saved predictions and timing comparisons."""

import json

from .adapter import capture
from .build_history import read_history
from .build_log import compare_log, read_log
from .build_timing import analyze_runs
from .cli_common import command, planning_arguments, project_arguments
from .model import read_snapshot
from .plan import plan
from .plan_render import render, render_actual, render_timing
from .plan_validation import validate_plan


def configure(parser):
    parser.description = "Plan strict local builds without building or pulling artifacts."
    parser.add_argument("targets", nargs="*", metavar="TARGET", help="Live targets or exact roots in a snapshot")
    inputs = parser.add_mutually_exclusive_group()
    inputs.add_argument("--snapshot", metavar="FILE", help="Use saved cache observations (- reads stdin)")
    inputs.add_argument("--from-plan", metavar="FILE", help="Compare a saved JSON plan with --actual")
    inputs.add_argument(
        "--run",
        dest="runs",
        nargs=2,
        metavar=("SNAPSHOT", "LOG"),
        action="append",
        help="Analyze a pre-build snapshot and scheduler log, repeat oldest first for rerun comparisons",
    )
    planning_arguments(parser)
    parser.add_argument(
        "--check",
        action="store_true",
        help="Exit 1 for pending work, --actual discrepancies or incomplete --run evidence",
    )
    project_arguments(parser)


def predict(args):
    if args.snapshot:
        if args.directory or args.option:
            raise ValueError("--snapshot cannot be combined with live project options")
        graph = read_snapshot(args.snapshot, level="graph")
    else:
        if not args.targets:
            raise ValueError("Supply a target or --snapshot")
        graph = capture(
            args.targets,
            args.directory,
            args.option,
            cache_state=True,
            timeout=args.timeout,
            output_limit=args.output_limit,
        )
    report = plan(
        graph,
        args.targets if args.snapshot else None,
        deps=args.deps or "run",
        cold=args.cold,
        retry_failed=args.retry_failed,
        jobs=args.jobs,
        history=read_history(args.build_history) if args.build_history else None,
    )
    if not args.cold and not args.snapshot:
        report["cache_source"] = "live"
    return report


def saved_plan(args):
    if not args.actual or any(
        (
            args.targets,
            args.directory,
            args.option,
            args.cold,
            args.retry_failed,
            args.jobs,
            args.deps,
            args.build_history,
        )
    ):
        raise ValueError("--from-plan requires --actual and cannot change the saved selection or estimates")
    with open(args.from_plan, encoding="utf-8") as stream:
        return validate_plan(json.load(stream))


def run(args):
    if args.runs:
        if args.actual or args.directory or args.option:
            raise ValueError("--run cannot use --actual or live project options")
        report = analyze_runs(
            args.runs,
            targets=args.targets,
            deps=args.deps or "run",
            cold=args.cold,
            retry_failed=args.retry_failed,
            jobs=args.jobs,
            history=read_history(args.build_history) if args.build_history else None,
        )
        print(
            json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True)
            if args.format == "json"
            else render_timing(report)
        )
        return int(args.check and not report["complete"])
    if args.actual and not (args.snapshot or args.from_plan):
        raise ValueError("--actual requires a pre-build --snapshot or --from-plan")
    if args.actual == args.snapshot == "-":
        raise ValueError("Only one input may be read from stdin")
    report = saved_plan(args) if args.from_plan else predict(args)
    if args.actual:
        report["actual"] = compare_log(report, read_log(args.actual))
        changed = not report["actual"]["consistent"]
    else:
        changed = report["build"] or not report["complete"]
    if args.format == "json":
        print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        if not args.from_plan:
            print(render(report))
        if args.actual:
            print(render_actual(report["actual"]))
    return 1 if args.check and changed else 0


def main(argv=None):
    return command("bst-plan", configure, run, argv, intermixed=True)

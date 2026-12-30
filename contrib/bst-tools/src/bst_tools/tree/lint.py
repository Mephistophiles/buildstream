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
"""Command arguments, input selection and exit status for bst-lint."""

import json

from bst_tools.core.cli import positive_int

from . import lint_usage
from .adapter import capture
from .build_history import read_history
from .cli_common import command, project_arguments
from .lint_checks import check, policy
from .lint_metrics import METRICS, read_sizes
from .lint_render import render
from .model import read_snapshot
from .usage_options import byte_arguments, review_limits, streams


def configure(parser):
    parser.description = (
        "Check dependency policies without editing the project. Default checks: cycles and redundant edges."
    )
    parser.add_argument("targets", nargs="*", metavar="TARGET")
    parser.add_argument("--target", action="append", default=[], help="Select an exact graph root (repeatable)")
    parser.add_argument("--snapshot", metavar="FILE", help="Read a saved graph (- for stdin)")
    parser.add_argument(
        "--baseline", metavar="FILE", help="Only fail on new findings vs this graph snapshot (- for stdin)"
    )
    parser.add_argument(
        "--strict-context", action="store_true", help="Require comparable baseline, snapshot and timing contexts"
    )
    byte_arguments(parser)
    parser.add_argument("--trace", action="append", metavar="JSONL", help="Current bst-trace journal (repeatable)")
    parser.add_argument("--baseline-trace", action="append", metavar="JSONL", help="Baseline bst-trace journal (repeatable)")
    parser.add_argument("--baseline-size", metavar="FILE", help="Baseline bst-du JSON report for size-growth")
    parser.add_argument("--size", metavar="FILE", help="Current bst-du JSON report for size-growth")
    parser.add_argument("--build-history", metavar="FILE", help="Common job timings for critical-path-growth")
    parser.add_argument(
        "--limit",
        type=positive_int,
        metavar="N",
        help="Text rows per rule and target (default: 20 with --baseline, unlimited otherwise)",
    )
    parser.add_argument("--config", metavar="FILE", help="Versioned YAML or JSON policy replacing the default checks")
    parser.add_argument(
        "--fail-on", choices=("error", "warning", "never"), default="error", help="Exit 1 threshold (default: error)"
    )
    project_arguments(parser)


def run(args):
    limits = review_limits(args)
    rules = policy(args.config)
    roots = args.targets + args.target
    if [args.snapshot, args.baseline, *(args.trace or ()), *(args.baseline_trace or ())].count("-") > 1:
        raise ValueError("Only one input may be read from stdin")
    if args.trace and not args.config:
        rules.append({"id": "unused-build", "type": lint_usage.RULE, "severity": "warning"})
    if (args.trace or args.baseline_trace or any(r["type"] == lint_usage.RULE for r in rules)) and not args.snapshot:
        raise ValueError("Trace review requires --snapshot")
    if not args.baseline and (
        args.build_history or args.baseline_size or args.size or any(r["type"] in METRICS for r in rules)
    ):
        raise ValueError("Growth rules and measurements require --baseline")
    if bool(args.baseline_size) != bool(args.size):
        raise ValueError("Supply both --baseline-size and --size")

    baseline = read_snapshot(args.baseline) if args.baseline else None
    history = read_history(args.build_history) if args.build_history else None
    sizes = (read_sizes(args.baseline_size), read_sizes(args.size)) if args.size else None
    if args.snapshot:
        if args.directory or args.option:
            raise ValueError("Offline snapshots cannot use -C or project options")
        graph = read_snapshot(args.snapshot)
        selected = roots or None
    else:
        if not roots:
            raise ValueError("Supply at least one live target or --snapshot")
        selected = None  # Use resolved BuildStream target names.
        graph = capture(
            list(dict.fromkeys(roots)),
            args.directory,
            args.option,
            timeout=args.timeout,
            output_limit=args.output_limit,
        )
    result = check(
        graph,
        rules,
        selected,
        args.fail_on,
        baseline=baseline,
        history=history,
        sizes=sizes,
        strict_context=args.strict_context,
        traces=streams(args.trace) if args.trace else None,
        baseline_traces=streams(args.baseline_trace) if args.baseline_trace else None,
        **limits,
    )
    print(
        json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True)
        if args.format == "json"
        else render(result, args.limit)
    )
    return int(result["failed"])


def main(argv=None):
    return command("bst-lint", configure, run, argv, intermixed=True)

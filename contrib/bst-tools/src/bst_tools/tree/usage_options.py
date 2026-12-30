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
"""Shared options and streams for dependency reviews, with rendering for simulations."""

import sys

from bst_tools.core.cli import positive_int
from bst_tools.core.json_input import BATCH_LIMIT

from . import syscall_coverage
from .trace import DEFAULT_LIMIT


def byte_arguments(parser, *, single=False):
    parser.add_argument(
        "--max-bytes",
        type=positive_int,
        default=DEFAULT_LIMIT if single else None,
        metavar="N",
        help="Maximum bytes per trace journal (default 64 MiB, fixed 64 KiB per record)",
    )
    if not single:
        parser.add_argument(
            "--max-total-bytes",
            type=positive_int,
            metavar="N",
            help="Maximum trace bytes per review side (default 256 MiB)",
        )


def review_limits(args):
    if not args.trace and (args.max_bytes is not None or args.max_total_bytes is not None):
        raise ValueError("--max-bytes and --max-total-bytes require --trace")
    return {"max_bytes": args.max_bytes or DEFAULT_LIMIT, "max_total_bytes": args.max_total_bytes or BATCH_LIMIT}


def trace_argument(parser):
    byte_arguments(parser)
    parser.add_argument(
        "--trace",
        action="append",
        metavar="JSONL",
        help="Restrict --suggest-build to unobserved inputs in every journal (repeatable, - for stdin)",
    )


def validate_trace_options(args):
    if not args.snapshot or not args.suggest_build:
        raise ValueError("--trace requires --snapshot and --suggest-build CONSUMER")
    if args.remove or args.remove_edge or args.remove_role or args.check:
        raise ValueError("Use trace review separately from explicit removals and --check")
    if [args.snapshot, *args.trace].count("-") > 1:
        raise ValueError("Only one input may read stdin")


def streams(paths):
    for path in paths:
        if path == "-":
            yield sys.stdin.buffer
        else:
            with open(path, "rb") as stream:
                yield stream


def render(review):
    lines = [
        f"Trace review for {review['consumer']}   {len(review['eligible'])} eligible build role(s)",
        "Advisory only. Validate by rebuilding and testing in a disposable copy.",
    ]
    for item in review["attempts"]:
        gaps = ", ".join(item["gaps"]) or "selected syscalls only"
        lines.append(
            f"  {item['run_id']} #{item['attempt']}   {item['status']}   coverage {item['coverage']} ({gaps})"
        )
        lines.extend("    " + line for line in syscall_coverage.details(item))
        if item["compatibility"]["reasons"]:
            lines.append("    Build suggestions withheld   " + ", ".join(item["compatibility"]["reasons"]))
        for name, status in item["providers"].items():
            lines.append(f"    {status:<12} {name}")
    if not review["edits"]:
        lines.append("  No build roles selected for simulation.")
    for edit in review["edits"]:
        remaining = "+".join(edit["after"]) or "remove edge"
        lines.append(f"  {edit['provider']}   {'+'.join(edit['before'])} -> {remaining}")
    for name in review["build_inputs"]["removed"]:
        lines.append(f"    Lost build input   {name}")
    for row in review["build_inputs"]["retained"]:
        lines.append("    Surviving build path   " + " -> ".join(row["path"]))
    return lines

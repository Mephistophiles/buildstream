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
"""Offline bst-usage command."""

import json
import sys
from contextlib import nullcontext

from bst_tools.core import cli

from . import hints, usage_options
from .cli_common import command
from .model import read_snapshot
from .usage import analyze, render


def configure(parser):
    parser.description = "Review build dependency usage in a saved bst-trace journal."
    parser.add_argument("trace", metavar="TRACE", help="JSON Lines journal (- for stdin)")
    parser.add_argument("--snapshot", metavar="FILE", help="Strict snapshot for dependency paths and direct roles")
    parser.add_argument("--consumer", metavar="ELEMENT", help="Inspect attempts for one consumer")
    parser.add_argument("--provider", metavar="ELEMENT", help="Show this provider across consumers")
    parser.add_argument("--file", metavar="PATH", help="Find providers staging an absolute sandbox path")
    parser.add_argument("--only-unobserved", action="store_true", help="List providers without a witness for review")
    usage_options.byte_arguments(parser, single=True)
    cli.output_options(parser)
    hints.configure(parser)


def run(args):
    if args.snapshot == args.trace == "-":
        raise ValueError("Only one input may read stdin")
    graph = read_snapshot(args.snapshot, level="graph") if args.snapshot else None
    with nullcontext(sys.stdin.buffer) if args.trace == "-" else open(args.trace, "rb") as stream:
        try:
            report = analyze(
                stream,
                graph=graph,
                consumer=args.consumer,
                provider=args.provider,
                filename=args.file,
                only_unobserved=args.only_unobserved,
                limit=args.max_bytes,
            )
        except ValueError as exc:
            source = "stdin" if args.trace == "-" else repr(args.trace)
            raise ValueError(f"{source}: {exc}") from exc
    print(json.dumps(report, indent=2, sort_keys=True) if args.format == "json" else render(report))
    hints.usage(args, report)
    return 0


def main(argv=None):
    return command("bst-usage", configure, run, argv)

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
"""Capture a portable snapshot from a live BuildStream project."""

import json

from .adapter import capture
from .cli_common import capture_limits, command, option_argument
from .model import write_snapshot


def configure_parser(parser, *, legacy=False):
    parser.description = "Capture the full dependency graph as a portable JSON snapshot."
    parser.add_argument(
        "targets", nargs="+", metavar="TARGET", help="Element names, including junction-qualified names"
    )
    parser.add_argument("-C", "--directory", help="BuildStream project directory (default: current directory)")
    option_argument(parser, "--option")
    parser.add_argument(
        "-o",
        "--output",
        required=legacy,
        default="-",
        metavar="FILE",
        help="Output file, replaced atomically. Use - for stdout" + ("" if legacy else " (default)"),
    )
    capture_limits(parser)
    if not legacy:
        parser.add_argument("--cache-state", action="store_true", help="Save current bst show states for bst-plan")
    parser.add_argument(
        "--details", action="store_true", help="Capture resolved configuration, variables and environment"
    )
    parser.add_argument(
        "--provenance", action="store_true", help="Capture YAML input sources; requires the provenance backend"
    )
    parser.add_argument("--history", action="store_true", help="Capture YAML override history; requires --provenance")


def run_snapshot(args):
    graph = capture(
        args.targets,
        args.directory,
        args.option,
        detailed=args.details,
        cache_state=getattr(args, "cache_state", False),
        provenance=args.provenance,
        output_limit=args.output_limit,
        history=args.history,
        timeout=args.timeout,
    )
    if args.output == "-":
        print(json.dumps(graph.as_dict(), ensure_ascii=False, indent=2, sort_keys=True))
    else:
        write_snapshot(graph, args.output)
    return 0


def main(argv=None):
    return command("bst-snapshot", configure_parser, run_snapshot, argv)

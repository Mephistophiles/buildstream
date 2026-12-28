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
"""Capture a live BuildStream graph or convert a portable snapshot offline."""

from .adapter import capture
from .cli_common import capture_limits, command, option_argument
from .model import read_snapshot, write_snapshot
from .storage import FORMATS


def configure_parser(parser):
    parser.description = "Capture the full dependency graph or convert an existing snapshot."
    parser.add_argument(
        "targets", nargs="*", metavar="TARGET", help="Element names, including junction-qualified names"
    )
    parser.add_argument("-C", "--directory", help="BuildStream project directory (default: current directory)")
    option_argument(parser, "--option")
    parser.add_argument(
        "--from-snapshot", metavar="FILE", help="Validate and convert a snapshot offline (- reads stdin)"
    )
    parser.add_argument(
        "--format",
        choices=FORMATS,
        help="Storage format (default: gzip for .gz, packed for .bstsnap, JSON otherwise)",
    )
    parser.add_argument(
        "-o",
        "--output",
        default="-",
        metavar="FILE",
        help="Output file, replaced atomically. Use - for stdout (default)",
    )
    capture_limits(parser)
    parser.set_defaults(timeout=None)  # Distinguish an explicit capture limit during conversion.
    parser.add_argument("--cache-state", action="store_true", help="Save current bst show states for bst-plan")
    parser.add_argument(
        "--details", action="store_true", help="Capture resolved configuration, variables and environment"
    )
    parser.add_argument(
        "--provenance", action="store_true", help="Capture YAML input sources; requires the provenance backend"
    )
    parser.add_argument("--history", action="store_true", help="Capture YAML override history; requires --provenance")


def run_snapshot(args):
    if args.from_snapshot is not None:
        if (
            args.targets
            or args.directory is not None
            or args.timeout is not None
            or args.output_limit is not None
            or args.option
            or args.details
            or args.cache_state
            or args.provenance
            or args.history
        ):
            raise ValueError("--from-snapshot cannot be combined with targets or capture options")
        graph = read_snapshot(args.from_snapshot)
    else:
        if not args.targets:
            raise ValueError("Supply at least one target or --from-snapshot")
        graph = capture(
            args.targets,
            args.directory,
            args.option,
            detailed=args.details,
            cache_state=args.cache_state,
            provenance=args.provenance,
            output_limit=args.output_limit,
            history=args.history,
            **({"timeout": args.timeout} if args.timeout is not None else {}),
        )
    write_snapshot(graph, args.output, storage=args.format)
    return 0


def main(argv=None):
    return command("bst-snapshot", configure_parser, run_snapshot, argv)

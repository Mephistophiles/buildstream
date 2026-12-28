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
"""Argument parsing and exit-status handling shared by the command entry points."""

import argparse
import sys

from bst_tools.core.cli import positive_float, positive_int


def option_argument(parser, *flags):
    parser.add_argument(
        *flags,
        nargs=2,
        action="append",
        default=[],
        metavar=("NAME", "VALUE"),
        help="BuildStream project option; repeatable",
    )


def capture_limits(parser):
    parser.add_argument(
        "--timeout", type=positive_float, default=300, metavar="SECONDS", help="Timeout per bst command (default: 300)"
    )
    parser.add_argument(
        "--output-limit",
        type=positive_int,
        metavar="BYTES",
        help="Limit per bst output stream (default: 256 MiB with provenance, 32 MiB otherwise)",
    )


def project_limits(parser):
    parser.add_argument(
        "--timeout", type=positive_float, default=120, metavar="SECONDS", help="Timeout per bst command (default: 120)"
    )
    parser.add_argument(
        "--output-limit",
        type=positive_int,
        default=32 * 1024 * 1024,
        metavar="BYTES",
        help="Maximum captured bytes per bst stream (default: 32 MiB); overflow is an error",
    )


def project_arguments(parser, *, formats=("text", "json"), default_format="text"):
    parser.add_argument("-C", "--directory", help="BuildStream project directory (default: current directory)")
    option_argument(parser, "-o", "--option")
    project_limits(parser)
    parser.add_argument(
        "--format",
        choices=formats,
        default=default_format,
        help=f"Output format (default: {default_format})",
    )


def command(prog, configure, handler, argv=None, *, intermixed=False):
    parser = argparse.ArgumentParser(prog=prog)
    configure(parser)
    parse = parser.parse_intermixed_args if intermixed else parser.parse_args
    args = parse(argv)
    try:
        return handler(args)
    except (OSError, ValueError) as error:
        print(f"{prog}: {error}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


def planning_arguments(parser):
    parser.add_argument("--actual", metavar="LOG", help="Compare a pre-build prediction with one bst --log-file log")
    parser.add_argument(
        "--deps",
        "-d",
        choices=("run", "build", "all", "none"),
        help="Initial bst build dependency selection (default: run)",
    )
    parser.add_argument("--cold", action="store_true", help="Simulate an empty artifact cache")
    parser.add_argument("--retry-failed", action="store_true", help="Count failed artifacts as retry candidates")
    parser.add_argument("--build-history", metavar="FILE", help="Estimate work from successful job times")
    parser.add_argument(
        "--jobs", "-j", type=positive_int, help="Simulate N workers, or supply actual builder capacity with --run"
    )

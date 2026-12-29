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
"""Select one offline inventory or release operation for bst-sbom."""

from bst_tools.core import cli

from . import hints, sbom_inventory_cli, sbom_release_cli
from .cli_common import command
from .sbom_index_cli import validate_index
from .sbom_render import render, render_comparison

__all__ = ("configure", "main", "render", "render_comparison", "run")


def configure(parser):
    parser.description = "Inventory images, explain dependencies and verify portable releases offline."
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--image", action="append", metavar="TAR", help="Final archive, repeat for cross-image search")
    source.add_argument(
        "--report",
        nargs=2,
        action="append",
        metavar=("NAME", "JSON"),
        help="Search a named bst-sbom JSON inventory (repeatable)",
    )
    source.add_argument(
        "--export-release",
        nargs=2,
        metavar=("SPEC", "DIR"),
        help="Publish a new offline release directory from a producer JSON spec",
    )
    source.add_argument("--validate-release", metavar="DIR", help="Check a portable release and its native reports")
    source.add_argument("--containment", metavar="DIR", help="Trace intact archive members in a release directory")
    source.add_argument("--make-scope", action="store_true", help="Print portable JSON pins for the supplied bundles")
    source.add_argument("--release-scope", metavar="JSON", help="Search a pinned cross-repository collection offline")
    parser.add_argument(
        "--index", metavar="DB", help="Reuse local postings for reports, containment, release scopes and comparisons"
    )
    parser.add_argument("--index-stats", action="store_true", help="Print index counters as JSON on stderr")
    sbom_release_cli.configure(parser, source)
    sbom_inventory_cli.configure(parser)
    cli.output_options(parser, ("text", "json", "spdx-json"))
    hints.configure(parser)


def run(args):
    validate_index(args)
    handler = sbom_release_cli.select_handler(args) or sbom_inventory_cli.run
    return handler(args)


def main(argv=None):
    return command("bst-sbom", configure, run, argv)

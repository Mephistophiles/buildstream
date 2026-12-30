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
"""Common inputs for release review and CI."""

from bst_tools.core.cli import positive_float, positive_int

from .release_binding import bind_variant
from .release_review import ReleaseInputs, compare_releases
from .sbom_index_cli import query_index

SIDES = ("before", "after")
SELECTORS = ("output", "from_release", "element", "digest")
OPTIONS = {f"{side}_{name}" for side in SIDES for name in ("bundle", "assembly", "expectations", "report", "trace")}
POLICIES = {"fail_on_new", "forbid_provider", "require_complete"}
LIMITS = ("max_depth", "max_entries", "max_paths", "timeout")
COMPARISON = (
    OPTIONS | POLICIES | set(SELECTORS) | set(LIMITS)
    | {"cas_variant", "member", "source_path", "relation", "index", "index_stats"}
)


def traversal_options(group, *, nested=False):
    group.add_argument("--max-depth", type=positive_int, metavar="N", help="Maximum hops (default 16, up to 64)")
    group.add_argument(
        "--max-entries", type=positive_int, metavar="N", help="Shared file and header limit (default 100000)"
    )
    if nested:
        group.add_argument(
            "--max-expanded-bytes", type=positive_int, metavar="N", help="Shared scan byte limit (default 128 MiB)"
        )
    group.add_argument(
        "--max-paths", type=positive_int, metavar="N", help="Path and frontier limit (default 100, up to 1000)"
    )
    group.add_argument("--timeout", type=positive_float, metavar="SECONDS", help="Traversal time (default 30)")


def selectors(start):
    start.add_argument(
        "--cas-variant",
        nargs=5,
        metavar=("INVENTORY", "PACKAGE", "KEY", "REPO", "ELEMENT"),
        help="Match a private bst-cas inventory strong key and files roots to declared outputs",
    )
    start.add_argument("--from-release", metavar="ID", help="Select all outputs in one bundle")
    start.add_argument("--output", metavar="ID:OUTPUT", help="Select a scoped output")
    start.add_argument("--element", metavar="NAME", help="Select an exact qualified element")
    start.add_argument("--digest", metavar="SHA256", help="Select all producers of these archive bytes")


def configure(parser, source, *, review=False):
    source.add_argument(
        "--compare-releases",
        nargs=2,
        metavar=("BEFORE", "AFTER"),
        help="Compare pinned release scopes offline",
    )
    group = parser.add_argument_group("Release comparison")
    if review:
        group.add_argument("--index", metavar="DB", help="Reuse release inventories in a local index")
        group.add_argument("--index-stats", action="store_true", help="Print index counters as JSON on stderr")
        selectors(group.add_mutually_exclusive_group())
        group.add_argument("--relation", choices=("contained", "assembled"))
        group.add_argument("--source-path", metavar="PATH")
        group.add_argument("--member", metavar="NAME")
        traversal_options(group)
    group.add_argument(
        "--fail-on-new",
        action="store_true",
        help="Fail for a new confirmed file or consumer",
    )
    group.add_argument(
        "--forbid-provider",
        action="append",
        metavar="REPO",
        help="Reject verified imports from this repository",
    )
    group.add_argument(
        "--require-complete",
        action="store_true",
        help="Require complete comparison evidence",
    )
    for side in SIDES:
        group.add_argument(
            f"--{side}-bundle",
            nargs=2,
            action="append",
            metavar=("ID", "DIR"),
            help="Bind a pinned bundle (repeatable)",
        )
        group.add_argument(
            f"--{side}-assembly",
            metavar="PLAN",
            help="Replay a bound assembly plan on this side",
        )
        group.add_argument(
            f"--{side}-expectations",
            metavar="JSON",
            action="append",
            help="Check required destinations bound to this side's scope",
        )
        group.add_argument(
            f"--{side}-report",
            nargs=2,
            action="append",
            metavar=("ID:OUTPUT", "JSON"),
            help="Native assembly evidence",
        )
        group.add_argument(
            f"--{side}-trace",
            nargs=2,
            action="append",
            metavar=("ID:INPUT", "JSONL"),
            help="Staged input observation",
        )


def comparison(args):
    def inputs(side, scope):
        paths = getattr(args, side + "_expectations") or ()
        if len(paths) > 1:
            raise ValueError(f"Supply only one --{side}-expectations file")
        return ReleaseInputs(
            scope,
            getattr(args, side + "_bundle") or (),
            assembly=getattr(args, side + "_assembly"),
            expectations=paths[0] if paths else None,
            attachments=getattr(args, side + "_report") or (),
            traces=getattr(args, side + "_trace") or (),
        )

    before, after = args.compare_releases
    if args.index_stats and args.index is None:
        raise ValueError("--index-stats requires --index DB")
    variant = bind_variant(args.cas_variant, args.timeout)
    with query_index(args) as index:
        return compare_releases(
            inputs("before", before),
            inputs("after", after),
            **{key: getattr(args, key) for key in (*SELECTORS, *LIMITS)},
            cas_variant=variant,
            relation=args.relation,
            source_path=args.source_path,
            member=args.member,
            fail_on_new=args.fail_on_new,
            forbidden=args.forbid_provider or (),
            require_complete=args.require_complete,
            index=index,
        )

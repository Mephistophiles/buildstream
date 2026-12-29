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

SIDES = ("before", "after")
SELECTORS = ("output", "from_release", "element", "digest")
OPTIONS = {f"{side}_{name}" for side in SIDES for name in ("bundle", "assembly", "report", "trace")}
POLICIES = {"fail_on_new", "forbid_provider", "require_complete"}


def selectors(start):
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
        selectors(group.add_mutually_exclusive_group())
        group.add_argument("--relation", choices=("contained", "assembled"))
        group.add_argument("--source-path", metavar="PATH")
        group.add_argument("--member", metavar="NAME")
    else:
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


def comparison(args, *, limits=None):
    from .release_compare import compare
    from .release_search import query

    start = {k: getattr(args, k) for k in SELECTORS if getattr(args, k) is not None}
    if len(start) != 1:
        raise ValueError("Select --output, --from-release, --element or --digest for both scopes")
    if (args.before_assembly is None) != (args.after_assembly is None):
        raise ValueError("Supply both --before-assembly and --after-assembly")
    relation = "assembled" if args.before_assembly is not None else "contained"
    if getattr(args, "relation", None) not in (None, relation):
        raise ValueError(f"Expected --relation {relation} for this comparison")
    searches = []
    inventories = {side: {} for side in SIDES}
    for side, scope in zip(SIDES, args.compare_releases):
        searches.append(
            query(
                scope,
                getattr(args, side + "_bundle") or (),
                **start,
                relation=relation,
                assembly=getattr(args, side + "_assembly"),
                attachments=getattr(args, side + "_report") or (),
                traces=getattr(args, side + "_trace") or (),
                source_path=args.source_path,
                member=args.member,
                limits=limits(args) if limits else None,
                inventory_paths=inventories[side],
            )
        )
    return compare(
        *searches,
        selector=start,
        inventories=inventories,
        fail_on_new=getattr(args, "fail_on_new", False),
        forbidden=getattr(args, "forbid_provider", None) or (),
        require_complete=getattr(args, "require_complete", False),
    )

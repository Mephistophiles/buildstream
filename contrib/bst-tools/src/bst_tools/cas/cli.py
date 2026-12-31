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
"""Headless inspection and maintenance of the shared derived index."""

import argparse
import json
import math
import sys

from bst_tools.artifacts import open_cas
from bst_tools.core import cli

from .aliases import ALIASES, dispatch


def days(value):
    number = float(value)
    if not math.isfinite(number) or number < 0:
        raise argparse.ArgumentTypeError("must be finite and nonnegative")
    return number


def search_pattern(value):
    if not value or any(c in value for c in ("\x00", "\n", "\r")) or ".." in value.split("/"):
        raise ValueError("Expected a filename or artifact-root path pattern without '..'")
    return "*/" + value if "/" not in value else "/" + value.lstrip("/")


def safe(value):
    return "".join(c if c.isprintable() else repr(c)[1:-1] for c in str(value))


def _size(size):
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if size < 1024:
            return f"{size:g} B" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} PiB"


def _delta(size):
    return ("+" if size > 0 else "-" if size < 0 else "") + _size(abs(size))


def _binding_lines(change, *, full_keys=False):
    for field, label in (
        ("changed_keys", "Retained keys with changed trees"),
        ("files_changed_keys", "Changed installed files"),
        ("buildtree_changed_keys", "Changed build trees"),
        ("buildtree_only_keys", "Build tree only"),
        ("pairing_only_keys", "Changed files/build tree pairings only"),
        ("same_output_keys", "New keys with identical installed output"),
        ("added_refs", "Added refs"),
        ("lost_refs", "Lost refs"),
        ("rebound_refs", "Rebound refs"),
    ):
        if change[field]:
            yield f"    {label}   {change[field]}"
    examples = change.get("changed_key_examples", ())
    prefixes = [key[:12] for key in examples]
    if full_keys or len(set(prefixes)) < len(examples):
        for key in examples:
            yield f"    Changed key   {key}"
    elif examples:
        yield "    Changed key prefixes   " + ", ".join(prefixes)


def _turnover(result):
    total = len(result["observations"])
    lines = [
        (
            f"Worker   {safe(result['worker'])}   Scope   {result['scope']}   Observations   {total}   "
            f"Missing   {result['missing_observations']}   Known transitions   {result['known_intervals']}/{total - 1}"
        ),
        "Distinct bytes across all packages",
    ]
    for interval in result["intervals"]:
        label = f"  #{interval['from_sequence']} -> #{interval['to_sequence']}"
        d = interval["delta"]
        if d is None:
            lines.append(f"{label}   unknown ({interval['missing']} missing observations)")
        else:
            lines.append(
                f"{label}   +{_size(d['added_bytes'])}   -{_size(d['lost_bytes'])}   "
                f"retained {_size(d['retained_bytes'])}   keys +{d['added_keys']} -{d['lost_keys']} "
                f"({d['returned_keys']} returns)   new sole {_size(d['new_sole_bytes'])} "
                f"shared {_size(d['new_shared_bytes'])}   changed keys {d['changed_keys']}"
            )
    lines += [
        f"Showing {len(result['rows'])} of {result['matched']} matches by {result['sort']}",
        (
            f"{'PRESENT':>10} {'KEYS':>7} {'INCOMING':>12} {'NEW':>12} {'NEW SOLE':>12} "
            f"{'NEW SHARED':>12} {'ALREADY':>12} {'PEAK EXCL':>12} {'LOST KEYS':>10} {'RETURNS':>8} {'CHANGED':>8}   PACKAGE"
        ),
    ]
    for row in result["rows"]:
        present = f"{row['present']}/{total}"
        fields = ("incoming_bytes", "new_bytes", "new_sole_bytes", "new_shared_bytes", "already_present_bytes")
        amounts = " ".join(f"{_size(row[k]) if row[k] is not None else 'unknown':>12}" for k in fields)
        known = [d for d in row["deltas"] if d is not None]
        lost = row["lost_keys"] if known else "?"
        changed = row["changed_keys"] if known else "?"
        returns = sum(d["returned_keys"] for d in known) if known else "?"
        lines.append(
            f"{present:>10} {row['distinct_keys']:>7} {amounts} {_size(row['peak_exclusive_bytes']):>12} "
            f"{lost:>10} {returns:>8} {changed:>8}   {safe(row['element'])}"
        )
        for pair, change in zip(result["intervals"], row["deltas"]):
            if change and (change["changed_keys"] or change["rebound_refs"] or change["same_output_keys"]):
                lines.append(f"    #{pair['from_sequence']} -> #{pair['to_sequence']}")
                lines.extend(_binding_lines(change, full_keys=True))
    if any(item["unkeyed_refs"] for item in result["observations"]):
        lines.append("Some refs have no strong key. Key counts include known strong keys only.")
    lines.append(
        "Package bytes overlap. Only adjacent scans contribute changes. Builds, hits and eviction causes are unknown."
    )
    lines.append("Check worker and quota logs for writes and disk use. Shared arrivals count once globally.")
    return "\n".join(lines)


def render(query, result):
    if query == "turnover":
        return _turnover(result)
    if query == "explore":
        lines = [
            f"Local artifact refs   {result['refs']}   Packages   {result['packages']}   Scope   {result['scope']}",
            f"Distinct file data   {_size(result['unique_bytes'])}   Shared across packages   {_size(result['shared_bytes'])}",
            f"Showing {len(result['rows'])} of {result['matched']} matches by {result['sort']}",
            f"{'REFS':>6} {'KEYS':>6} {'VARIANTS':>9} {'TOTAL':>12} {'EXCLUSIVE':>12} {'EXTRA':>12}   PACKAGE",
        ]
        for row in result["rows"]:
            lines.append(
                f"{row['refs']:>6} {row['keys']:>6} {row['variants']:>9} {_size(row['bytes']):>12} "
                f"{_size(row['exclusive_bytes']):>12} {_size(row['extra_bytes']):>12}   {safe(row['element'])}"
            )
        lines.append("EXTRA counts distinct bytes beyond the largest variant. EXCLUSIVE covers scanned packages only.")
        lines.append(
            "Retained keys do not measure builds, hits or evictions. Use bst-cache-audit with snapshots and logs."
        )
        if any(row["unkeyed_refs"] for row in result["rows"]):
            lines.append("Some refs have no strong key. KEYS counts known strong keys only.")
        if "comparison" in result:
            comparison = result["comparison"]
            if comparison is None:
                lines.append("Comparison unavailable because this scan is incomplete.")
            else:
                lines.append(
                    f"Distinct file data change across all packages   {_delta(comparison['unique_bytes_delta'])}"
                )
                lines.append(f"Changes since previous scan   {comparison['count']}   Ranked by absolute byte change")
                if not comparison["bindings_available"]:
                    lines.append("Key-to-tree changes unavailable. Save the next baseline with --inventory FILE.")
                if not comparison["sharing_available"]:
                    lines.append("Exclusive byte changes unavailable in this baseline.")
                for change in comparison["changes"]:
                    delta = change["bytes_delta"]
                    lines.append(
                        f"  {_delta(delta):>13}   keys +{change['added_keys']} -{change['lost_keys']}   "
                        f"{change['state']}   {safe(change['element'])}"
                    )
                    if change["exclusive_bytes_delta"]:
                        lines.append(f"    Exclusive bytes   {_delta(change['exclusive_bytes_delta'])}")
                    if comparison["bindings_available"]:
                        lines.extend(_binding_lines(change))
        if "observation" in result:
            capture = result["observation"]
            lines.append(f"Observation   {safe(capture['worker'])}   #{capture['sequence']}   {capture['id']}")
        if result["without_tree"]:
            lines.append(f"Refs without a selected tree   {result['without_tree']}")
        if not result["complete"]:
            lines.append("INCOMPLETE   Changed or missing refs and objects can affect rankings and sharing estimates.")
            for error in result["errors"]:
                lines.append(f"  {safe(error['ref'])}: {safe(error['message'])}")
        return "\n".join(lines)

    if query == "index-cache":
        lines = [
            f"CAS directory: {safe(result['cas_directory'])}",
            f"Artifact refs: {safe(result['refs_directory'])}",
            f"SQLite index:  {safe(result['index_path'])}",
            (
                f"Read {result['refs']} refs; indexed {result['indexed_trees']} unique trees; "
                f"{result['reused_refs']} duplicate refs; {result['without_files']} without files."
            ),
            "Status: " + ("complete" if result["complete"] else "INCOMPLETE"),
        ]
        for error in result["errors"]:
            lines.append(f"  {safe(error['ref'])}: {safe(error['message'])}")
        return "\n".join(lines)
    if query == "stats":
        lines = [
            f"CAS directory: {safe(result['cas_directory'])}",
            f"SQLite index:  {safe(result['index_path'])}",
            f"Indexed trees: {result['trees']}",
            f"Cached analyses: {result['analyses']}",
            "These counts describe the derived index, not all objects in BuildStream CAS.",
        ]
        if not result["trees"]:
            lines.append("Index is empty. Run bst-cas index-cache or search a project: bst-cas find NAME TARGET.bst")
        return "\n".join(lines)
    if query in ("find", "index"):
        lines = []
        for entry in result["entries"]:
            lines.append(safe(entry["path"]))
            detail = f"  {entry['kind']}, {entry['size']} bytes"
            if entry.get("link_target") is not None:
                detail += " -> " + safe(entry["link_target"])
            lines.append(detail)
            lines.append("  tree: " + safe(entry.get("tree_digest", result.get("tree_digest"))))
        lines.append(
            f"{len(result['entries'])} matching entries."
            if query == "find"
            else f"{len(result['entries'])} indexed entries."
        )
        if query == "find":
            lines.append("Scope: previously indexed metadata only; current CAS availability is not checked.")
            if not result["entries"]:
                lines.append("To search project artifacts without pre-indexing: bst-cas find NAME TARGET.bst")
        return "\n".join(lines)
    return "Deleted index records: " + ", ".join(f"{k}={v}" for k, v in result["deleted"].items())


def common_options(parser, *, subcommand=False, find=False):
    default = argparse.SUPPRESS if subcommand else None
    parser.add_argument("--cas-directory", default=default, help="Override automatic local CAS discovery")
    parser.add_argument("--cas-index", default=default, help="Derived SQLite index outside the CAS (or BST_CAS_INDEX)")
    if subcommand and not find:
        cli.output_options(parser, default=argparse.SUPPRESS, help="Output format (default: text)")
    else:
        # A project find emits JSON Lines. Historical find emits one document.
        parser.add_argument(
            "--format", choices=("text", "json", "jsonl"), default=argparse.SUPPRESS if subcommand else "text"
        )
        parser.add_argument(
            "--json",
            dest="format",
            action="store_const",
            const="auto",
            default=argparse.SUPPRESS,
            help="Use the selected command's native JSON or JSON Lines output",
        )
        parser.add_argument(
            "--jsonl",
            dest="format",
            action="store_const",
            const="jsonl",
            default=argparse.SUPPRESS,
            help="JSON Lines for project searches",
        )


def parser():
    p = cli.argument_parser(
        prog="bst-cas",
        description="Explore local artifact storage, inspect the derived index or search for files.",
    )
    common_options(p)
    commands = p.add_subparsers(dest="command", required=True)
    build = commands.add_parser("index", help="Read and cache a REAPI Directory tree")
    build.add_argument("digest", help="Files tree digest HASH/SIZE from bst show artifact-cas-digest")
    cache = commands.add_parser("index-cache", help="Index all local artifact files trees without loading a project")
    cache.add_argument("--refs-directory", help="Artifact refs override (default: sibling artifacts/refs of CAS)")
    explore = commands.add_parser("explore", help="Rank local packages by retained keys, variants and distinct bytes")
    explore.add_argument("pattern", nargs="?", default="*", help="Case-sensitive project/element glob")
    explore.add_argument("--refs-directory", help="Override the local artifacts/refs directory")
    explore.add_argument(
        "--scope",
        choices=("all", "files", "buildtree"),
        default="all",
        help="Installed files, saved build trees or both (default)",
    )
    explore.add_argument(
        "--sort", choices=("extra", "bytes", "exclusive", "keys", "variants", "refs"), default="extra"
    )
    export = explore.add_mutually_exclusive_group()
    export.add_argument(
        "--inventory", metavar="FILE", help="Write all key-to-tree bindings to a new private JSONL file"
    )
    export.add_argument("--observation", metavar="FILE", help="Export private file membership for offline turnover")
    explore.add_argument("--worker", help="Stable worker identity for --observation")
    explore.add_argument("--sequence", type=cli.positive_int, help="Capture number, incremented even for missed scans")
    explore.add_argument("--compare", metavar="FILE", help="Compare with an inventory or complete --all --json scan")
    turnover = commands.add_parser("turnover", help="Rank packages offline from ordered --observation files")
    turnover.add_argument("observations", nargs="+", metavar="FILE", help="Complete observations, oldest first")
    turnover.add_argument("--pattern", default="*", help="Case-sensitive project/element glob")
    turnover.add_argument("--sort", choices=("present", "keys", "incoming", "new", "changed", "exclusive"), default="incoming")
    cli.output_options(turnover, default=argparse.SUPPRESS, help="Output format (default: text)")
    for command in (explore, turnover):
        count = command.add_mutually_exclusive_group()
        count.add_argument("--top", type=cli.positive_int, default=20, help="Maximum packages to display (default 20)")
        count.add_argument("--all", action="store_true", help="Display all matching packages")
    find = commands.add_parser("find", help="Search indexed metadata or find live owners with TARGET arguments")
    find.add_argument("pattern", help="Filename or case-sensitive path glob")
    find.add_argument("targets", nargs="*", help="Search live project artifacts instead of existing index metadata")
    cli.project_options(find)
    cli.dependency_option(find, "all")
    find.add_argument("--digest", help="Restrict search to one indexed tree")
    stats = commands.add_parser("stats", help="Show cache paths and derived-index counts")
    prune = commands.add_parser("prune", help="Remove old derived records; never remove CAS objects")
    prune.add_argument("--older-than", type=days, default=30, metavar="DAYS")
    for command in (build, cache, explore, find, stats, prune):
        common_options(command, subcommand=True, find=command is find)
    for name, description in ALIASES.items():
        commands.add_parser(name, add_help=False, help=description)
    return p


def run(args, forwarded):
    if args.command in ALIASES:
        return dispatch(args, forwarded)
    if args.command == "find":
        args.pattern = search_pattern(args.pattern)
        if args.targets:
            if args.digest:
                raise ValueError("--digest cannot be combined with live targets")
            return dispatch(args, [])
        if args.directory or args.option or args.deps != "all":
            raise ValueError("Project options require TARGET arguments")
    if args.format == "jsonl":
        raise ValueError("Index commands emit one JSON document. Use --format json")
    if args.command == "turnover":
        from .turnover import turnover

        if args.cas_directory or args.cas_index:
            raise ValueError("Offline turnover accepts only saved observations")
        result = turnover(args.observations, pattern=args.pattern, sort=args.sort, top=None if args.all else args.top)
        _print(args, result)
        return 0
    with open_cas(args.cas_directory, args.cas_index) as index:
        if args.command == "index-cache":
            from .cache import index_cache

            def progress(result):
                if args.format == "text" and sys.stderr.isatty() and result["refs"] % 100 == 0:
                    print(f"Read {result['refs']} refs, indexed {result['indexed_trees']} trees...", file=sys.stderr)

            result = index_cache(index, args.refs_directory, progress)
        elif args.command == "explore":
            from .explore import explore

            result = explore(
                index,
                args.refs_directory,
                scope=args.scope,
                sort=args.sort,
                top=None if args.all else args.top,
                pattern=args.pattern,
                compare=args.compare,
                inventory=args.inventory,
                capture=args.observation,
                worker=args.worker,
                sequence=args.sequence,
            )
        elif args.command == "index":
            result = {"tree_digest": args.digest, "entries": index.tree(args.digest), "stats": index.stats()}
        elif args.command == "find":
            result = {"entries": index.find(args.pattern, args.digest), "scope": "indexed-metadata-only"}
        elif args.command == "prune":
            result = {"deleted": index.prune(args.older_than)}
        else:
            result = {**index.stats(), "cas_directory": str(index.cas_directory), "index_path": str(index.database)}
        _print(args, result)
        if args.command in ("index-cache", "explore") and not result["complete"]:
            return 2
        return 1 if args.command == "find" and not result["entries"] else 0


def _print(args, result):
    if args.format in ("auto", "json"):
        print(json.dumps({"format_version": 1, "query": args.command, **result}, ensure_ascii=True, indent=2))
    else:
        print(render(args.command, result))


def main(argv=None):
    p = parser()
    args, forwarded = p.parse_known_args(argv)
    if args.command not in ALIASES and forwarded:
        p.error("unrecognized arguments: " + " ".join(forwarded))

    def diagnostic(message):
        cli.document_error("bst-cas", message, as_json=args.format in ("auto", "json"), safe=safe)

    return cli.invoke("bst-cas", lambda: run(args, forwarded), diagnostic=diagnostic)


if __name__ == "__main__":
    sys.exit(main())

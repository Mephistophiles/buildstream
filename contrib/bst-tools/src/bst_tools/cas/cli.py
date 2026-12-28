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


def render(query, result):
    if query == "index-cache":
        lines = [
            f"CAS directory: {safe(result['cas_directory'])}",
            f"Artifact refs: {safe(result['refs_directory'])}",
            f"SQLite index:  {safe(result['index_path'])}",
            f"Read {result['refs']} refs; indexed {result['indexed_trees']} unique trees; "
            f"{result['reused_refs']} duplicate refs; {result['without_files']} without files.",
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
        description="Inspect the derived index or use a compatible local artifact search command.",
    )
    common_options(p)
    commands = p.add_subparsers(dest="command", required=True)
    build = commands.add_parser("index", help="Read and cache a REAPI Directory tree")
    build.add_argument("digest", help="Files tree digest HASH/SIZE from bst show artifact-cas-digest")
    cache = commands.add_parser("index-cache", help="Index all local artifact files trees without loading a project")
    cache.add_argument("--refs-directory", help="Artifact refs override (default: sibling artifacts/refs of CAS)")
    find = commands.add_parser("find", help="Search indexed metadata or find live owners with TARGET arguments")
    find.add_argument("pattern", help="Filename or case-sensitive path glob")
    find.add_argument("targets", nargs="*", help="Search live project artifacts instead of existing index metadata")
    cli.project_options(find)
    cli.dependency_option(find, "all")
    find.add_argument("--digest", help="Restrict search to one indexed tree")
    stats = commands.add_parser("stats", help="Show cache paths and derived-index counts")
    prune = commands.add_parser("prune", help="Remove old derived records; never remove CAS objects")
    prune.add_argument("--older-than", type=days, default=30, metavar="DAYS")
    for command in (build, cache, find, stats, prune):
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
    with open_cas(args.cas_directory, args.cas_index) as index:
        if args.command == "index-cache":
            from .cache import index_cache

            def progress(result):
                if args.format == "text" and sys.stderr.isatty() and result["refs"] % 100 == 0:
                    print(f"Read {result['refs']} refs, indexed {result['indexed_trees']} trees...", file=sys.stderr)

            result = index_cache(index, args.refs_directory, progress)
        elif args.command == "index":
            result = {"tree_digest": args.digest, "entries": index.tree(args.digest), "stats": index.stats()}
        elif args.command == "find":
            result = {"entries": index.find(args.pattern, args.digest), "scope": "indexed-metadata-only"}
        elif args.command == "prune":
            result = {"deleted": index.prune(args.older_than)}
        else:
            result = {**index.stats(), "cas_directory": str(index.cas_directory), "index_path": str(index.database)}
        print(
            json.dumps({"format_version": 1, "query": args.command, **result}, ensure_ascii=True, indent=2)
            if args.format in ("auto", "json")
            else render(args.command, result)
        )
        if args.command == "index-cache" and not result["complete"]:
            return 2
        return 1 if args.command == "find" and not result["entries"] else 0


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

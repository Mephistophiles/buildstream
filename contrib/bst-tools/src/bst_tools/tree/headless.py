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
"""Command-line interface to the dependency graph queries."""

import json
import sys
from functools import partial
from pathlib import Path

from bst_tools.core.cli import positive_int
from bst_tools.core.process import CliRunner

from .adapter import capture
from .cli_common import command, project_arguments
from .graph_query import dependency_chains, query_graph, subset
from .graph_render import render_graph, render_rebuild, tree_lines
from .model import read_snapshot
from .saved_query import replay_query, write_query

# Keep the original query helpers available to existing command users.
__all__ = (
    "dependency_chains",
    "main_chains",
    "main_path",
    "main_paths",
    "main_print",
    "main_rdeps",
    "main_rebuild",
    "query_graph",
    "query_main",
    "render_graph",
    "subset",
    "tree_lines",
)

DESCRIPTIONS = {
    "tree": "Print a dependency tree from a project or snapshot",
    "rdeps": "Find an element's consumers within the loaded graph",
    "paths": "Show one shortest dependency path per requested target",
    "path": "Show a shortest dependency path between two elements",
    "chains": "List simple dependency chains between two elements",
    "rebuild": "Select elements on dependency paths from a target to a changed element",
}


def configure_parser(parser, query):
    parser.description = DESCRIPTIONS[query]
    pair = query in ("path", "chains", "rebuild")
    if pair:
        parser.add_argument("source", nargs="?", metavar="FROM", help="Exact starting element name")
        parser.add_argument("element", nargs="?", metavar="TO", help="Exact destination element name")
        parser.set_defaults(targets=[])
    else:
        if query != "tree":
            parser.add_argument("element", nargs="?", help="Exact element name to query in the loaded graph")
        parser.add_argument("targets", nargs="*", metavar="TARGET", help="Explicit graph roots for live projects")

    parser.add_argument("--snapshot", metavar="FILE", help="Read a saved graph without bst (- reads stdin)")
    saved = parser.add_mutually_exclusive_group()
    saved.add_argument("--save-query", metavar="FILE", help="Save query parameters in a separate JSON file")
    saved.add_argument("--replay-query", metavar="FILE", help="Run a saved query against --snapshot")
    parser.add_argument(
        "--scope",
        choices=("all", "run", "build"),
        help="Dependency scope (default: all)",
    )
    if query == "tree":
        parser.add_argument("--match", metavar="TEXT", help="Match names and retain their ancestor context")
    if query == "rdeps":
        parser.add_argument("--direct", action="store_true", help="Only immediate consumers (default: transitive)")
    if query == "chains":
        parser.add_argument(
            "--max-chains",
            type=positive_int,
            metavar="N",
            help="Maximum chains to print (default: 1000; truncation exits 3)",
        )
    if query == "rebuild":
        parser.add_argument(
            "--build-history", metavar="FILE", help="Estimate serial work and critical path on stderr or in JSON"
        )
        project_arguments(parser, formats=("elements", "json"), default_format="elements")
    else:
        project_arguments(parser)
    parser.set_defaults(command=query)


def query_main(query, argv=None):
    name = {"tree": "bst-print", "rebuild": "bst-rebuild-select"}.get(query, f"bst-{query}")
    return command(name, partial(configure_parser, query=query), run_graph_query, argv, intermixed=True)


main_print = partial(query_main, "tree")
main_rdeps = partial(query_main, "rdeps")
main_paths = partial(query_main, "paths")
main_path = partial(query_main, "path")
main_chains = partial(query_main, "chains")
main_rebuild = partial(query_main, "rebuild")


def _validate_arguments(args):
    if args.snapshot and (args.targets or args.directory or args.option):
        raise ValueError("--snapshot cannot be combined with live targets or project arguments")
    if args.replay_query is not None:
        if not args.snapshot:
            raise ValueError("--replay-query requires --snapshot")
        overrides = ("source", "element", "scope", "match", "max_chains")
        if any(getattr(args, key, None) is not None for key in overrides) or getattr(args, "direct", False):
            raise ValueError("--replay-query cannot be combined with query arguments")
        return
    if args.command != "tree" and args.element is None:
        raise ValueError(f"Missing required element for {args.command}")
    if not args.snapshot and not args.targets and args.command not in ("path", "chains", "rebuild"):
        raise ValueError(args.command + " requires graph targets or --snapshot")
    if args.save_query is not None:
        for path in (args.snapshot, getattr(args, "build_history", None)):
            if path and Path(path).resolve() == Path(args.save_query).resolve():
                raise ValueError("--save-query requires a separate output file")


def run_graph_query(args):
    _validate_arguments(args)
    runner = CliRunner(args.timeout, args.output_limit)
    try:
        if args.snapshot:
            embedded = args.format == "json" and args.command in ("tree", "rdeps")
            graph = read_snapshot(args.snapshot, level="full" if embedded else "graph")
        else:
            targets = args.targets
            if args.command in ("path", "chains", "rebuild"):
                targets = list(dict.fromkeys([args.source, args.element]))
            graph = capture(targets, args.directory, args.option, run=runner)
        if args.replay_query is not None:
            report = replay_query(graph, args.replay_query, command=args.command)
        else:
            report = query_graph(
                graph,
                args.command,
                scope=args.scope or "all",
                element=getattr(args, "element", None),
                match=getattr(args, "match", None),
                direct=getattr(args, "direct", False),
                source=getattr(args, "source", None),
                max_chains=getattr(args, "max_chains", None) or 1000,
            )
            if args.save_query is not None:
                write_query(report, args.save_query)
        if args.command == "rebuild":
            return render_rebuild(report, args, graph)
        if args.command in ("tree", "rdeps") and args.format == "text":
            for line in tree_lines(report):
                print(line)
            return 0
        output = (
            json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True)
            if args.format == "json"
            else render_graph(report)
        )
        if output:
            print(output)
        if report.get("truncated"):
            print("bst-chains: chain limit reached; increase --max-chains for more results", file=sys.stderr)
            return 3
        return 1 if args.command in ("path", "chains") and not report["paths"] else 0
    finally:
        runner.cancel()

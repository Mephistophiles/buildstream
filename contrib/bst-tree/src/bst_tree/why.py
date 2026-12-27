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
"""Explain dependency membership with root-relative evidence."""

import json
import sys
from itertools import pairwise

from .adapter import capture
from .cli_common import capture_limits, command, option_argument
from .input_diff import location
from .model import Graph, read_snapshot
from .semantic import SCOPES
from .traversal import path_to, walk


def _edge(graph, parent, child):
    origins = (graph.provenance or {}).get(parent, {}).get("dependency_origins", {})
    return {
        "from": parent,
        "to": child,
        "types": sorted(graph.edges[parent, child]),
        "origin": origins.get(child),
    }


def _view(graph, adjacency, root, element, scope):
    edges = {}
    parents = walk(adjacency, [root], scope, edges=edges)
    path = path_to(parents, element, scope)
    return {
        "path": path,
        "edges": [_edge(graph, a, b) for a, b in pairwise(path)] if path else [],
        "introducers": [_edge(graph, a, element) for a in sorted(a for a, b in edges if b == element)],
    }


def explain_why(graph, element, *, targets=None, scope="all"):
    if scope not in SCOPES:
        raise ValueError(f"Unknown scope: {scope}")
    roots = sorted(set(graph.targets if targets is None else targets))
    if not roots:
        raise ValueError("At least one target is required")
    missing = (set(roots) | {element}) - graph.nodes.keys()
    if missing:
        raise ValueError("Absent from the loaded graph: " + ", ".join(sorted(missing)))
    adjacency = graph.adjacency()
    # Stop at the queried element. Consumers reachable only through it are
    # cycle back-edges, not independent ways to introduce the dependency.
    adjacency[element] = []
    rows = []
    for root in roots:
        views = (
            {}
            if root == element
            else {
                role: _view(graph, adjacency, root, element, role) for role in (SCOPES if scope == "all" else (scope,))
            }
        )
        rows.append(
            {
                "target": root,
                "is_target": root == element,
                "reachable": root == element or bool(views[scope]["path"]),
                "roles": [role for role in ("build", "run") if role in views and views[role]["path"]],
                "scopes": views,
            }
        )
    return {"format_version": 1, "query": "why", "element": element, "scope": scope, "targets": rows}


def _describe(edge):
    origin = edge["origin"]
    suffix = "  " + location(origin) if origin else ""
    return f"{edge['from']} -> {edge['to']} [{'/'.join(edge['types'])}]{suffix}"


def render(report):
    lines = [report["element"]]
    for row in report["targets"]:
        lines.append("\n" + row["target"])
        if row["is_target"]:
            lines.append("  Selected target")
            continue
        if not row["reachable"]:
            lines.append("  Unreachable in the selected scope")
            continue
        roles = row["roles"]
        lines.append("  " + (" / ".join("@" + r for r in roles) or "Full graph only"))
        seen = {}
        for role, view in row["scopes"].items():
            if view["path"]:
                # Combine views only when all their evidence is identical.
                key = tuple(view["path"]), tuple(e["from"] for e in view["introducers"])
                seen.setdefault(key, []).append(role)
        for group in seen.values():
            view = row["scopes"][group[0]]
            labels = ["Full graph" if r == "all" else "@" + r for r in group]
            lines.append("  Shortest path (" + ", ".join(labels) + ")")
            lines.extend("    " + _describe(edge) for edge in view["edges"])
            others = [edge for edge in view["introducers"] if edge != view["edges"][-1]]
            if others:
                lines.append("  Also introduced by")
                lines.extend("    " + _describe(edge) for edge in others)
    return "\n".join(lines)


def configure(parser):
    parser.description = "Show dependency roles, shortest paths and introducing declarations."
    parser.add_argument(
        "names", metavar="ELEMENT", nargs="+", help="TARGET ELEMENT, or ELEMENT with --target or --snapshot"
    )
    parser.add_argument("--target", action="append", help="Exact root to inspect, repeatable")
    parser.add_argument("--snapshot", metavar="FILE", help="Use a saved graph (- for stdin)")
    parser.add_argument("--scope", choices=SCOPES, default="all")
    parser.add_argument(
        "--provenance", action="store_true", help="Capture live YAML locations with the private backend"
    )
    parser.add_argument("-C", "--directory", help="BuildStream project directory (default: current directory)")
    option_argument(parser, "-o", "--option")
    capture_limits(parser)
    parser.add_argument("--format", choices=("text", "json"), default="text")


def run(args):
    if len(args.names) > 2 or (len(args.names) == 2 and args.target):
        raise ValueError("Use TARGET ELEMENT or ELEMENT with repeatable --target")
    targets = args.names[:-1] or args.target
    if args.snapshot:
        if args.directory or args.option or args.provenance:
            raise ValueError("--snapshot uses captured data only. Omit -C, project options and --provenance.")
        graph = Graph.from_dict(json.load(sys.stdin)) if args.snapshot == "-" else read_snapshot(args.snapshot)
    else:
        if not targets:
            raise ValueError("Live queries require a target")
        graph = capture(
            targets,
            args.directory,
            args.option,
            provenance=args.provenance,
            timeout=args.timeout,
            output_limit=args.output_limit,
        )
        targets = graph.targets
    report = explain_why(graph, args.names[-1], targets=targets, scope=args.scope)
    print(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) if args.format == "json" else render(report)
    )
    return 0 if any(row["reachable"] for row in report["targets"]) else 1


def main(argv=None):
    return command("bst-why", configure, run, argv, intermixed=True)

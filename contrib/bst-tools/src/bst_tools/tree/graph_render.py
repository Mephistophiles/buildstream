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
"""Text and streaming presentation of dependency and rebuild queries."""

import json
import shlex
import sys

from .input_diff import location
from .traversal import steps


def render_graph(report):
    if report["query"] == "chains":
        return "\n".join(" -> ".join(p["nodes"]) for p in report["paths"])
    if report["query"] in ("paths", "path"):
        return "\n".join(" -> ".join(p["nodes"]) for p in report["paths"]) or "No paths in the selected scope."
    return "\n".join(tree_lines(report))


def tree_lines(report):
    """Emit branches incrementally so deep indentation need not be buffered."""
    graph = report["graph"]
    reverse = report["query"] == "rdeps"
    adjacency = {n: [] for n in graph["nodes"]}
    for edge in graph["edges"]:
        parent, child = (edge["to"], edge["from"]) if reverse else (edge["from"], edge["to"])
        adjacency[parent].append((child, edge["types"]))
    yield f"{'Consumers' if reverse else 'Dependencies'} (scope={report['scope']}; {len(adjacency)} elements):"
    if not adjacency:
        yield "No matching elements in the selected scope."
    if reverse and not report["consumers"] and adjacency:
        yield "No consumers in the loaded graph and selected scope."
    expanded = set()
    # Expand each (element, phase) once, including shared dependencies and cycles. The
    # original directed edges remain in JSON, which never repeats subtrees.
    phase = report["scope"]
    if reverse and phase == "build":
        phase = "run"
    roots = report["roots"]
    if phase == "all":
        # Preserve disconnected snapshot elements in the unrestricted tree.
        roots = roots + sorted(adjacency)
    for root in roots:
        if (root, phase) in expanded:
            continue
        stack = [((root, phase), 0, ())]
        while stack:
            state, depth, kinds = stack.pop()
            name, _ = state
            label = "  " * depth + name + (" [" + "/".join(kinds) + "]" if kinds else "")
            if state in expanded:
                yield label + " (already shown)"
                continue
            yield label
            expanded.add(state)
            for child, types in reversed(list(steps(adjacency, state, reverse=reverse))):
                stack.append((child, depth + 1, types))


def render_rebuild(report, args, graph):
    if args.build_history:
        from .build_history import estimate, read_history
        from .plan_render import render_estimate

        report["estimate"] = estimate(report["elements"], read_history(args.build_history), edges=report["edges"], graphs=(graph,))
        if args.format == "elements":
            print(render_estimate(report["estimate"]), file=sys.stderr)
    if args.format == "json":
        print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    elif report["elements"]:
        print(shlex.join(report["elements"]))
    return 0 if report["elements"] else 1


def _describe(edge):
    origin = edge["origin"]
    suffix = "  " + location(origin) if origin else ""
    return f"{edge['from']} -> {edge['to']} [{'/'.join(edge['types'])}]{suffix}"


def render_why(report):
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

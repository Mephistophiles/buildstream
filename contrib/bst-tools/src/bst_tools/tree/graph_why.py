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
"""Explain why an element is reachable from each target."""

from itertools import pairwise

from .traversal import ROLES, SCOPES, path_to, walk


def _view(graph, adjacency, root, element, scope):
    edges = {}
    parents = walk(adjacency, [root], scope, edges=edges)
    path = path_to(parents, element, scope)
    return {
        "path": path,
        "edges": [graph.edge_evidence(a, b) for a, b in pairwise(path)] if path else [],
        "introducers": [graph.edge_evidence(a, element) for a in sorted(a for a, b in edges if b == element)],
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
                "roles": [role for role in ROLES if role in views and views[role]["path"]],
                "scopes": views,
            }
        )
    return {"format_version": 1, "query": "why", "element": element, "scope": scope, "targets": rows}

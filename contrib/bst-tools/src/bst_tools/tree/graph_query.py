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
"""Structural queries and path selection on an existing graph."""

from dataclasses import replace
from itertools import pairwise

from .model import Graph
from .rebuild import rebuild_report
from .traversal import reachable, steps, walk

QUERIES = ("tree", "rdeps", "paths", "path", "chains", "rebuild")


def dependency_chains(graph, source, destination, limit):
    """Enumerate simple paths iteratively, pruning nodes that cannot reach TO."""
    if limit < 1:
        raise ValueError("max_chains must be positive")
    if destination not in graph.nodes:
        return [], False
    candidates = reachable(graph.adjacency(reverse=True), destination)
    if source not in candidates:
        return [], False
    adjacency = graph.adjacency()
    path, active, results = [source], {source}, []
    stack = [steps(adjacency, (source, graph.scope))]
    while stack:
        if path[-1] == destination:
            if len(results) == limit:
                return results, True
            results.append(list(path))
            child = None
        else:
            child = next(stack[-1], None)
        if child is None:
            stack.pop()
            active.remove(path.pop())
        else:
            state, _ = child
            name, _ = state
            if name in candidates and name not in active:
                path.append(name)
                active.add(name)
                stack.append(steps(adjacency, state))
    return results, False


def subset(graph, names, roots, edges=None):
    return Graph(
        list(roots),
        {n: graph.nodes[n] for n in sorted(names)},
        {
            e: kinds
            for e, kinds in graph.edges.items()
            if e[0] in names and e[1] in names and (edges is None or e in edges)
        },
        graph.metadata,
        {n: graph.details[n] for n in sorted(names)} if graph.details is not None else None,
        {n: graph.provenance[n] for n in sorted(names)} if graph.provenance is not None else None,
        cache_state={n: graph.cache_state[n] for n in names} if graph.cache_state is not None else None,
        scope=graph.scope,
    )


def query_graph(graph, command, *, scope="all", element=None, match=None, direct=False, source=None, max_chains=1000):
    if graph.scope != "all":
        raise ValueError("query_graph requires an unscoped graph. Pass scope as a query argument.")
    if command not in QUERIES:
        raise ValueError(f"Unknown graph query: {command}")
    if command != "tree" and element is None:
        raise ValueError(f"{command} requires an element")
    if command == "chains" and (type(max_chains) is not int or max_chains < 1):
        raise ValueError("max_chains must be a positive integer")
    if element is not None and element not in graph.nodes:
        raise ValueError(f"Element is absent from the loaded graph: {element}")
    if command in ("path", "chains", "rebuild"):
        if source not in graph.nodes:
            raise ValueError(f"Element is absent from the loaded graph: {source}")
        # Scope must be relative to the selected source, not snapshot roots.
        graph = replace(graph, targets=[source])
    view = graph.scoped(scope)
    report = {"format_version": 1, "query": command, "scope": scope, "requested_targets": sorted(graph.targets)}
    if element is not None:
        report["element"] = element
        report["in_scope"] = element in view.nodes
    if command in ("path", "chains", "rebuild"):
        report["source"] = source
    if command == "rebuild":
        report.update(rebuild_report(view, source, element))
        return report
    if command in ("paths", "path", "chains"):
        if command == "chains":
            paths, truncated = dependency_chains(view, source, element, max_chains)
            report.update(max_chains=max_chains, truncated=truncated)
        else:
            paths = view.paths_to(element)
        report["paths"] = [
            {
                "target": path[0],
                "nodes": path,
                "edges": [{"from": a, "to": b, "types": sorted(view.edges[a, b])} for a, b in pairwise(path)],
            }
            for path in paths
        ]
        return report
    roots = list(view.targets)
    if command == "rdeps" or match is not None:
        reverse = command == "rdeps"
        if reverse:
            report["direct"] = direct
            seeds = [element] if element in view.nodes else []
        else:
            seeds = sorted(n for n in view.nodes if match.casefold() in n.casefold())
            report["match"], report["matches"] = match, seeds
        edges = {}
        states = walk(view.adjacency(reverse=True), seeds, scope, reverse=True, edges=edges, direct=direct)
        names = {name for name, _ in states}
        if reverse:
            report["consumers"] = sorted(names - {element})
            roots = seeds
        else:
            # A requested root may appear solely as a runtime dependency
            # of another root. It must have a valid first step of its own.
            starts = set(seeds) | {a for (a, _), kinds in edges.items() if scope == "all" or scope in kinds}
            roots = [n for n in roots if n in starts]
        view = subset(view, names, roots, edges)
    report["roots"] = roots
    report["graph"] = view.as_dict()
    return report

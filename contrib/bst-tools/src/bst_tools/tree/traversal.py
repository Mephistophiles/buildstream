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
"""Snapshot traversal, alternative paths and component analysis."""

from collections import deque

from bst_tools.core.scope import ROLES, SCOPES, next_phase, path_to, steps, walk

__all__ = ["ROLES", "SCOPES", "alternatives", "components", "next_phase", "path_to", "reachable", "steps", "walk"]


def reachable(adjacency, start, scope="all"):
    return {name for name, _ in walk(adjacency, [start], scope)}


def alternatives(adjacency, parent, role, *, positions=None):
    """Find a path avoiding each direct edge, preserving its root-relative role."""
    seeds = [n for n, kinds in adjacency[parent] if role in kinds and n != parent]
    if len(seeds) < 2:
        return
    # On a DAG, no path beyond the last direct dependency can return to
    # another seed. This avoids repeatedly scanning the rest of a deep graph.
    last = max(positions[n] for n in seeds) if positions is not None else None
    # Two distinct first hops suffice. At most one is the edge to exclude.
    parents = {n: {n: None} for n in seeds}
    pending = deque((n, n) for n in seeds)
    while pending:
        node, first = pending.popleft()
        if positions is not None and positions[node] >= last:
            continue
        for child, kinds in adjacency[node]:
            if child == parent or "run" not in kinds:
                continue
            ways = parents.setdefault(child, {})
            if first in ways or len(ways) == 2:
                continue
            ways[first] = node
            if child in ways and ways[child] is None:
                path = [child]
                while path[-1] != first:
                    path.append(parents[path[-1]][first])
                yield [parent, *reversed(path)]
            pending.append((child, first))


def components(forward, reverse):
    """Strongly connected components in source-to-sink order for integer node IDs."""
    count = len(forward)
    # Iterative Kosaraju: snapshots may contain cycles and deep chains.
    visited, finished = set(), []
    for root in range(count):
        if root in visited:
            continue
        visited.add(root)
        stack = [(root, iter(forward[root]))]
        while stack:
            node, children = stack[-1]
            child = next(children, None)
            if child is None:
                finished.append(node)
                stack.pop()
            elif child not in visited:
                visited.add(child)
                stack.append((child, iter(forward[child])))
    component = [-1] * count
    groups = []
    for root in reversed(finished):
        if component[root] != -1:
            continue
        number = len(groups)
        members = []
        component[root] = number
        pending = [root]
        while pending:
            node = pending.pop()
            members.append(node)
            for parent in reverse[node]:
                if component[parent] == -1:
                    component[parent] = number
                    pending.append(parent)
        groups.append(members)
    return component, groups

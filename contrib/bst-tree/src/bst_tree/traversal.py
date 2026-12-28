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
"""Shared traversal of declared edges and root-relative BuildStream scopes."""

from collections import deque

ROLES = ("build", "run")
SCOPES = ("all", *ROLES)


def next_phase(phase, kinds, *, reverse=False):
    """Return the next traversal phase or None for a disallowed edge.

    A build path has one build edge followed by zero or more runtime
    edges. In reverse, a build-only edge ends the path. Reverse searches
    use the already scoped union, so a dual edge can continue as runtime
    whenever its parent has a predecessor in that union.
    """
    if phase == "all":
        return "all"
    if reverse:
        return "run" if "run" in kinds else "stop"
    return "run" if phase in kinds else None


def steps(adjacency, state, *, reverse=False):
    name, phase = state
    if phase == "stop":
        return
    for child, kinds in adjacency[name]:
        following = next_phase(phase, kinds, reverse=reverse)
        if following is not None:
            yield (child, following), kinds


def walk(adjacency, roots, scope="all", *, reverse=False, edges=None, destination=None, direct=False):
    """BFS parents keyed by (element, phase). Optionally collect *all* traversed edges."""
    if scope not in SCOPES:
        raise ValueError("Unknown dependency scope: " + scope)
    phase = "run" if reverse and scope == "build" else scope
    parents = {(root, phase): None for root in roots if root in adjacency}
    pending = deque(parents)
    while pending:
        state = pending.popleft()
        if state[0] == destination:
            break
        for child, kinds in steps(adjacency, state, reverse=reverse):
            if edges is not None:
                edge = (child[0], state[0]) if reverse else (state[0], child[0])
                edges[edge] = kinds
            if child not in parents:
                parents[child] = state
                if not direct:
                    pending.append(child)
    return parents


def reachable(adjacency, start, scope="all"):
    return {name for name, _ in walk(adjacency, [start], scope)}


def path_to(parents, destination, scope):
    """Recover a shortest path from a single-root forward walk."""
    state = destination, "all" if scope == "all" else "run"
    if (destination, scope) in parents and parents[destination, scope] is None:
        return [destination]
    if state not in parents:
        return None
    path = []
    while state is not None:
        path.append(state[0])
        state = parents[state]
    return path[::-1]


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
    """Strongly connected components of a directed graph indexed by integer node IDs."""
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

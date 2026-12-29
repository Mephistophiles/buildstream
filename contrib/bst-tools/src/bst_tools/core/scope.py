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


def destination_state(destination, scope):
    """State reached after at least one forward hop, including a revisit of a build root."""
    return destination, next_phase(scope, ROLES)


def path_to(parents, destination, scope):
    """Recover a shortest path from a single-root forward walk."""
    state = destination_state(destination, scope)
    if (destination, scope) in parents and parents[destination, scope] is None:
        return [destination]
    if state not in parents:
        return None
    path = []
    while state is not None:
        path.append(state[0])
        state = parents[state]
    return path[::-1]

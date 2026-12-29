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
"""Lazy shortest paths for live project queries."""

from .scope import ROLES, SCOPES, destination_state, path_to, steps, walk


class _Dependencies:
    """Expose sorted live dependency names as role-labelled edges without copying the graph."""

    def __init__(self, nodes):
        self.nodes = nodes

    def __contains__(self, name):
        return name in self.nodes

    def __getitem__(self, name):
        node = self.nodes[name]
        build, run = set(node["build-deps"]), set(node["runtime-deps"])
        for child in sorted(build | run):
            if child in build and child in run:
                yield child, ROLES
            elif child in build:
                yield child, ("build",)
            else:
                yield child, ("run",)


class Paths:
    """One shortest path per root, in input order. The source graph stays read-only."""

    @classmethod
    def for_scope(cls, nodes, roots, scope):
        return cls(_Dependencies(nodes), roots, scope=scope)

    def __init__(self, adjacency, roots, root_edges=None, *, scope=None):
        self.roots = tuple(roots)
        if scope is None:
            # Plain adjacency callers supply ordered children, optionally with separate first hops.
            scope = "all" if root_edges is None else "build"
            adjacency = {name: [(child, ("run",)) for child in children] for name, children in adjacency.items()}
            if root_edges is not None:
                for root in set(self.roots):
                    adjacency[root].extend((child, ("build",)) for child in root_edges[root])
        if scope not in (*SCOPES, "none"):
            raise ValueError("Unknown dependency scope: " + scope)
        self.scope = scope
        self.adjacency = adjacency
        self._parents = None
        self._incoming = None
        self._destination = None
        self._links = {}

    def _reverse_edges(self):
        # Invert the actual forward transitions. A build root can also occur
        # inside a path as a runtime dependency, with different outgoing edges.
        pending = [(root, self.scope) for root in dict.fromkeys(self.roots)]
        # Incoming lists double as discovery markers. Build starts can
        # never be reached by an edge, so they need no entry of their own.
        incoming = {state: [] for state in pending if state == destination_state(state[0], self.scope)}
        while pending:
            state = pending.pop()
            for rank, (child, _) in enumerate(steps(self.adjacency, state)):
                if child not in incoming:
                    incoming[child] = []
                    pending.append(child)
                incoming[child].append((*state, rank))
        return incoming

    def __contains__(self, name):
        """Check reachability without constructing any destination's paths."""
        if not self.roots or name not in self.adjacency:
            return False
        if self.scope == "none":
            return name in self.roots
        target = destination_state(name, self.scope)
        if len(self.roots) == 1:
            # One forward tree also serves scans of many different owners.
            if self._parents is None:
                self._parents = walk(self.adjacency, self.roots, self.scope)
            return target in self._parents or name == self.roots[0]
        if self._incoming is None:
            self._incoming = self._reverse_edges()
        return target in self._incoming or name in self.roots

    def _towards(self, name):
        target = destination_state(name, self.scope)
        links = {target: None}
        frontier = [target]
        while frontier:
            # All candidates in this layer have the same distance. Pick the
            # first forward edge, independently of reverse discovery order.
            choices = {}
            for child in frontier:
                for node, phase, rank in self._incoming.get(child, ()):
                    parent = node, phase
                    if parent not in links and (parent not in choices or rank < choices[parent][0]):
                        choices[parent] = rank, child
            for parent, (_, child) in choices.items():
                links[parent] = child
            frontier = choices
        return links

    def to(self, name):
        if name not in self:
            return []
        if self.scope == "none":
            return [[root] for root in self.roots if root == name]
        if len(self.roots) == 1:
            return [path_to(self._parents, name, self.scope)]

        if name != self._destination:
            self._links = self._towards(name)
            self._destination = name
        paths = []
        for root in self.roots:
            state = root, self.scope
            if root != name and state not in self._links:
                continue
            path = [root]
            while state[0] != name:
                state = self._links[state]
                path.append(state[0])
            paths.append(path)
        return paths

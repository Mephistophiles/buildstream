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
"""Cost indexes for an acyclic graph, ordered from consumers to dependencies."""

from dataclasses import dataclass
from functools import reduce
from graphlib import CycleError, TopologicalSorter

from .keygraph import members
from .traversal import walk


@dataclass(frozen=True)
class Work:
    count: int = 0
    covered: int = 0
    seconds: float = 0

    def __add__(self, other):
        return Work(self.count + other.count, self.covered + other.covered, self.seconds + other.seconds)

    def fields(self):
        return {
            "count": self.count,
            "covered": self.covered,
            "known_seconds": self.seconds if self.covered or not self.count else None,
            "serial_seconds": self.seconds if self.covered == self.count else None,
        }


def ordered_graph(graph, targets):
    """Only paths from requested roots participate, even with overlapping roots."""
    adjacency = graph.adjacency()
    parents = {name: [] for name, _ in walk(adjacency, targets)}
    for parent in parents:
        for child, roles in adjacency[parent]:
            parents[child].append((parent, roles))
    try:
        order = list(TopologicalSorter({n: [p for p, _ in edges] for n, edges in parents.items()}).static_order())
    except CycleError as exc:
        raise ValueError("Dependency cycle in selected graph: " + " -> ".join(exc.args[1])) from exc
    return order, adjacency, parents


def rebuild_costs(order, adjacency, parents, costs, explain):
    """Propagate strict build consumers without materializing all transitive edges.

    A runtime-only edge passes on consumers that stage the parent. It does
    not invalidate the parent itself. A build edge also includes the parent.
    """
    pending = {}
    ranking = []
    affected = None
    for index, name in enumerate(order):
        # Each incoming contribution contains a bit mask and its aggregate.
        # Start with the largest one and charge only newly encountered nodes.
        parts = pending.pop(name, [])
        mask, work = max(parts, key=lambda pair: pair[1].count, default=(0, Work()))
        for bits, _ in parts:
            added = bits & ~mask
            if added:
                for consumer in members(added, order):
                    work += costs[consumer]
                mask |= added
        own = work + costs[name]
        if parents[name]:
            ranking.append({"element": name, **own.fields()})
        if name == explain:
            affected = sorted([name, *members(mask, order)])
        if adjacency[name]:
            changed = (mask | (1 << index), own)
            for child, roles in adjacency[name]:
                if "build" in roles:
                    pending.setdefault(child, []).append(changed)
                elif mask:
                    pending.setdefault(child, []).append((mask, work))
    return ranking, affected


def exclusive_costs(order, parents, targets, costs):
    """Aggregate the jobs lost when a single incoming edge is removed.

    With a synthetic root connected to every target, a node in a DAG is
    dominated by the lowest common ancestor of its parents in the dominator
    tree. Binary lifting keeps joins cheap even on deep graphs.
    """
    roots = set(targets)
    incoming = {n: [] if n in roots else [p for p, _ in parents[n]] for n in order}
    totals, _ = dominated_work(incoming, costs)
    # If the child has another parent, that incoming path cannot use
    # the removed edge without forming a cycle.
    return {n: totals[n] for n in order if n not in roots and len(parents[n]) == 1}


def dominated_work(parents, costs):
    """Sum uniquely dependent work and return immediate dominators in a topologically ordered DAG."""
    order = list(parents)
    levels = max(1, len(order).bit_length())
    depth = {None: 0}
    up = {None: [None] * levels}

    def common(a, b):
        if depth[a] < depth[b]:
            a, b = b, a
        gap = depth[a] - depth[b]
        for bit in range(gap.bit_length()):
            if gap & (1 << bit):
                a = up[a][bit]
        if a == b:
            return a
        for bit in reversed(range(levels)):
            if up[a][bit] != up[b][bit]:
                a, b = up[a][bit], up[b][bit]
        return up[a][0]

    for name in order:
        parent = reduce(common, parents[name]) if parents[name] else None
        depth[name] = depth[parent] + 1
        ancestors = [parent]
        for bit in range(levels - 1):
            ancestors.append(up[ancestors[-1]][bit])
        up[name] = ancestors

    totals = costs.copy()
    for name in reversed(order):
        parent = up[name][0]
        if parent is not None:
            totals[parent] += totals[name]
    return totals, {n: up[n][0] for n in order}


def rank(rows, limit):
    rows.sort(
        key=lambda r: (
            -(r["known_seconds"] or 0),
            -r["count"],
            r.get("element", ""),
            r.get("from", ""),
            r.get("to", ""),
        )
    )
    return rows[:limit]

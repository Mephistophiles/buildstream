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
"""Measure build-scope consumer reports on a saved graph. Works with P52 and P53."""

import hashlib
import json
from time import perf_counter
from unittest.mock import patch

from bst_tools.tree import impact
from bst_tools.tree.model import Graph


def fixture(size, shape):
    roots = [f"app{i}" for i in range(size)]
    libs = [f"lib{i}" for i in range(size)]
    edges = {}
    for i, root in enumerate(roots):
        edges[root, libs[i if shape == "disjoint" else 0]] = frozenset(["build"])
        if shape != "disjoint" and i:
            edges[libs[i - 1], libs[i]] = frozenset(["run"])
    if shape == "cycle":
        edges[libs[-1], libs[0]] = frozenset(["run"])
    return Graph(roots, {key: {} for key in roots + libs}, edges, {}), libs[-1 if shape == "deep" else 0]


class Visits(dict):
    visits = 0

    def __getitem__(self, state):
        self.visits += 1
        return super().__getitem__(state)


def measure(graph, element, shape, query):
    counts = {"forward": 0, "reverse": 0, "index_states": 0, "index_edges": 0, "max_root_states": 0}
    walk = impact.walk
    prune = getattr(impact, "_consumer_edges", None)
    forward = None

    def legacy(adjacency, roots, scope, **kwargs):
        parents = walk(adjacency, roots, scope, **kwargs)
        direction = "reverse" if kwargs.get("reverse") else "forward"
        counts[direction] += len(parents)
        counts["max_root_states"] = max(counts["max_root_states"], len(parents))
        return parents

    def indexed(incoming, *args):
        nonlocal forward
        reverse = Visits(incoming)
        forward = Visits(prune(reverse, *args))
        counts.update(reverse=reverse.visits, index_states=len(forward), index_edges=sum(map(len, forward.values())))
        return forward

    def view(*args):
        before = forward.visits
        result = original(*args)
        counts["max_root_states"] = max(counts["max_root_states"], forward.visits - before)
        return result

    original = impact._consumer_view
    hooks = {"_consumer_edges": indexed, "_consumer_view": view} if prune else {"walk": legacy}
    with patch.multiple(impact, **hooks):
        start = perf_counter()
        report = impact.consumers(graph, element, scope="build")
        elapsed = perf_counter() - start
    if forward is not None:
        counts["forward"] = forward.visits
    result = [row["scopes"]["build"] for row in report["targets"]]
    paths = sum(len(row["path"] or ()) for row in result)
    names = sum(len(row["direct"]) + len(row["transitive"]) for row in result)
    n = len(graph.targets)
    assert paths == {"shared": 2 * n, "disjoint": 2, "deep": n * (n + 1), "cycle": 2 * n}[shape]
    assert names == {"shared": n, "disjoint": 1, "deep": n * n, "cycle": n * n}[shape]
    digest = hashlib.sha256()
    for chunk in json.JSONEncoder(sort_keys=True).iterencode(report):
        digest.update(chunk.encode())
    print(
        json.dumps(
            dict(
                shape=shape,
                targets=n,
                query=query,
                **counts,
                paths=paths,
                consumers=names,
                ms=round(elapsed * 1000, 2),
                sha256=digest.hexdigest(),
            )
        ),
        flush=True,
    )
    return digest.digest()


if __name__ == "__main__":
    for shape in ("shared", "disjoint", "deep", "cycle"):
        for n in (250, 500, 1000, 2000):
            graph, element = fixture(n, shape)
            first = measure(graph, element, shape, "first")
            repeat = measure(graph, element, shape, "repeat")
            assert first == repeat

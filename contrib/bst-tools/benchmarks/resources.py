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
"""Measure one P20 workload per process with the installed bst-tools package."""

import argparse
import json
import resource
import sys
from collections import Counter
from time import perf_counter
from unittest.mock import patch

from bst_tools.tree.keygraph import KeyGraph
from bst_tools.tree.model import Graph
from bst_tools.tree.optimize import optimize
from bst_tools.tree.size import size_report


def fixture(size, chain=False):
    names = [f"n{i:06}.bst" for i in range(size + 1)]
    nodes = {
        name: {"kind": "manual", "key": f"{i:064x}", "source_info": [], "workspace": False}
        for i, name in enumerate(names)
    }
    edges = {(names[i if chain else 0], name): frozenset(["build"]) for i, name in enumerate(names[1:])}
    return Graph(names[:1], nodes, edges, {"strict": True})


def workload(case, size, counts):
    graph = fixture(size, chain=case == "du")
    if case == "du":

        class Manifest(dict):
            def values(self):
                counts["manifest_scans"] += 1
                return super().values()

        manifests = {
            n: Manifest(file={"type": "file", "size": 1, "sha256": node["key"]}) for n, node in graph.nodes.items()
        }
        return lambda: size_report(graph, manifests)
    if case in ("all", "top"):
        return lambda: optimize(graph, suggest_build=graph.targets[0], limit=None if case == "all" else 10)

    from bst_tools.tree.review_cache import comparison
    from bst_tools.tree.review_tui import ReviewApp

    other = fixture(size)
    for name in other.nodes:
        other.nodes[name]["key"] = "f" + other.nodes[name]["key"][1:]
    if case == "review":
        return lambda: ReviewApp(graph, other)

    class Series:
        def load(self, before, after):
            return other, graph, None, ("new", "old")

    app = ReviewApp(graph, other)

    def switch():
        pair = comparison(Series(), 1, 2, None, None, "keys", False)
        app.set_comparison(*pair.model.graphs, pair.model, pair.labels, pair.report)
        app.roots, app.target = pair.roots, pair.target
        app.update_context()
        return pair

    return switch


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=["review", "switch", "top", "all", "du"])
    parser.add_argument("--size", type=int, default=1000)
    args = parser.parse_args()
    counts = Counter()
    run = workload(args.case, args.size, counts)

    def count(fn):
        def measured(*a, **kw):
            counts[fn.__qualname__] += 1
            return fn(*a, **kw)

        return measured

    with (
        patch.object(KeyGraph, "__init__", count(KeyGraph.__init__)),
        patch.object(Graph, "adjacency", count(Graph.adjacency)),
    ):
        start = perf_counter()
        result = run()
        seconds = perf_counter() - start
        assert result
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    print(
        json.dumps(
            {
                **vars(args),
                "seconds": round(seconds, 5),
                "peak_mib": round(rss / (1048576 if sys.platform == "darwin" else 1024), 1),
                **counts,
            }
        )
    )


if __name__ == "__main__":
    main()

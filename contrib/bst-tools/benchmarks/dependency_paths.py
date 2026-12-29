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
"""Measure live paths on shared and disjoint closures, including a repeat and a new destination."""

import gc
import json
import tracemalloc
from time import perf_counter

from bst_tools.core.project import Paths


class Nodes(dict):
    visits = 0

    def __getitem__(self, key):
        self.visits += 1
        return super().__getitem__(key)


def measure(size, *, shared):
    roots = [f"app{i}" for i in range(size)]
    libs = [f"lib{i}" for i in range(size)]
    nodes = Nodes()
    for i, root in enumerate(roots):
        nodes[root] = {"build-deps": [libs[0 if shared else i]], "runtime-deps": []}
        runtime = libs[i + 1 : i + 2] if shared else []
        nodes[libs[i]] = {"build-deps": [], "runtime-deps": runtime}

    gc.collect()
    tracemalloc.start()
    try:
        start = perf_counter()
        paths = Paths.for_scope(nodes, roots, "build")
        setup_ms = (perf_counter() - start) * 1000
        legacy = hasattr(paths, "predecessors")
        last_links = None
        for query, dest in (("first", 0), ("repeat", 0), ("different", 1)):
            if query != "first":
                tracemalloc.reset_peak()
            start = perf_counter()
            result = paths.to(libs[dest])
            elapsed = (perf_counter() - start) * 1000
            peak = tracemalloc.get_traced_memory()[1]
            if legacy:
                entries = sum(map(len, paths.predecessors))
                visits = entries if query == "first" else 0
                index_edges = reverse_visits = 0
            else:
                entries = len(paths._links)
                # The reverse BFS visits each state in the new map once.
                reverse_visits = entries if id(paths._links) != last_links else 0
                last_links = id(paths._links)
                visits = nodes.visits
                nodes.visits = 0
                index_edges = sum(map(len, paths._incoming.values()))
            record = {
                "shape": "shared" if shared else "disjoint",
                "roots": size,
                "query": query,
                "setup_ms": round(setup_ms, 2),
                "query_ms": round(elapsed, 2),
                "visits": visits,
                "reverse_visits": reverse_visits,
                "index_edges": index_edges,
                "route_entries": entries,
                "paths": len(result),
                "path_entries": sum(map(len, result)),
                "peak_bytes": peak,
            }
            if shared:
                assert result == [[root, *libs[: dest + 1]] for root in roots]
            else:
                assert result == [[roots[dest], libs[dest]]]
            del result
            print(json.dumps(record))
    finally:
        tracemalloc.stop()


if __name__ == "__main__":
    for n in (250, 500, 1000, 2000):
        for shared_chain in (True, False):
            measure(n, shared=shared_chain)

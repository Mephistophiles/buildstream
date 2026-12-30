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
"""Count bst-du graph visits, file work, output and traced allocations on the A39 fixtures."""

import argparse
import gc
import hashlib
import itertools
import json
import tracemalloc
from time import perf_counter

from bst_tools.tree.model import Graph
from bst_tools.tree.size import size_report


def measure(n, shape, data):
    roots = [f"app{i}" for i in range(n)]
    libs = [f"lib{i}" for i in range(n)]
    nodes = {name: {"kind": "manual", "key": None} for name in roots + libs}
    shared = shape == "shared"
    edges = {(root, libs[0 if shared else i]): frozenset(["build"]) for i, root in enumerate(roots)}
    if shared:
        edges.update({(a, b): frozenset(["run"]) for a, b in itertools.pairwise(libs)})
    graph = Graph(roots, nodes, edges, {}, scope="build")
    visits = scans = files = 0

    class Rows(dict):
        def __getitem__(self, name):
            nonlocal visits
            visits += 1
            return super().__getitem__(name)

    class Manifest(dict):
        def values(self):
            nonlocal scans, files
            scans += 1
            files += len(self)
            return super().values()

    adjacency = graph.adjacency
    graph.adjacency = lambda: Rows(adjacency())
    manifests = {name: Manifest() for name in nodes}
    if data == "files":
        for i, manifest in enumerate(manifests.values()):
            manifest["file"] = {"type": "file", "sha256": str(i % 31), "size": 10}
    elif data == "missing":
        for name in libs:
            del manifests[name]

    gc.collect()
    tracemalloc.start()
    try:
        start = perf_counter()
        report = size_report(graph, manifests)
        ms = (perf_counter() - start) * 1000
        retained, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    rows = report["roots"] + report["elements"]
    missing = sum(
        len(row[field]["missing"]) for row in rows for field in ("closure", "own", "exclusive") if field in row
    )
    encoded = json.dumps(report, sort_keys=True).encode()
    print(
        json.dumps(
            {
                "shape": shape,
                "roots": n,
                "data": data,
                "visits": visits,
                "manifests": len(manifests),
                "scans": scans,
                "files": files,
                "ms": round(ms, 1),
                "retained": retained,
                "peak": peak,
                "rows": len(rows),
                "missing": missing,
                "json_bytes": len(encoded),
                "sha256": hashlib.sha256(encoded).hexdigest(),
            }
        ),
        flush=True,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", choices=["empty", "files", "missing"], default="empty")
    args = parser.parse_args()
    for count in (250, 500, 1000, 2000):
        for topology in ("shared", "disjoint"):
            measure(count, topology, args.data)

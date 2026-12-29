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
"""Measure runtime graph visits and retained trace evidence. See benchmarks/README.md."""

import gc
import itertools
import json
import tempfile
import tracemalloc
from pathlib import Path
from time import perf_counter

from bst_tools.tree.trace import encode
from bst_tools.tree.usage import _routes, analyze

TRACE = Path(__file__).resolve().parents[1] / "tests/tree/contracts/trace.jsonl"


class Adjacency(dict):
    visits = 0

    def __getitem__(self, key):
        self.visits += 1
        return super().__getitem__(key)


def routes(size, *, dense=False):
    roots = [f"root-{i:04}" for i in range(size)]
    chain = [f"lib-{i:04}" for i in range(size)]
    build, run = frozenset(["build"]), frozenset(["run"])
    graph = Adjacency(app=[(root, build) for root in roots])
    graph.update({root: [(chain[0], run)] for root in roots})
    graph.update({name: [(child, run)] for name, child in itertools.pairwise(chain)})
    graph[chain[-1]] = []
    staged = set(chain) if dense else {chain[-1]}
    start = perf_counter()
    _, paths, suppliers = _routes(graph, "app", staged)
    elapsed = perf_counter() - start
    assert paths[chain[-1]] == ["app", roots[0], *chain]
    assert all(suppliers[name] == roots for name in staged)
    return {
        "roots": size,
        "nodes": len(graph),
        "edges": sum(map(len, graph.values())),
        "staged": len(staged),
        "visits": graph.visits,
        "path_entries": sum(map(len, paths.values())),
        "root_entries": sum(map(len, suppliers.values())),
        "ms": round(elapsed * 1000, 2),
    }


def journal(count, *, same_attempt=False):
    header, start, stage, request, action, event, finish, stats, end = [
        json.loads(line) for line in TRACE.read_bytes().splitlines()
    ]
    with tempfile.TemporaryFile() as stream:
        for row in (header, start, stage, request, action, event):
            stream.write(encode(row))
        if same_attempt:
            stream.write(encode({**stage, "provider": "noise.bst", "paths": ["/noise"]}))
            noise = {**event, "path": "/noise"}
            options = {"provider": stage["provider"]}
        else:
            for row in ({**start, "element": "noise.bst"}, stage, request, action):
                stream.write(encode({**row, "attempt": 2}))
            noise = {**event, "attempt": 2}
            options = {"consumer": start["element"]}
        record = encode(noise)
        for _ in range(count):
            stream.write(record)
        if not same_attempt:
            stream.write(encode({**finish, "attempt": 2}))
        for row in (finish, stats, end):
            stream.write(encode(row))
        size = stream.tell()
        stream.seek(0)
        gc.collect()
        tracemalloc.start()
        try:
            result = analyze(stream, **options)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
    (item,) = result["attempts"]
    (dependency,) = item["dependencies"]
    assert len(dependency["inputs"]) == 1 and dependency["provider"] == stage["provider"]
    return {
        "filter": next(iter(options)),
        "unrelated": count,
        "journal_bytes": size,
        "report_bytes": len(encode(result)),
        "peak_bytes": peak,
    }


if __name__ == "__main__":
    for size in (250, 500, 1000):
        for dense in (False, True):
            print(json.dumps(routes(size, dense=dense)), flush=True)
    for count in (0, 10_000, 100_000):
        for same_attempt in (False, True):
            print(json.dumps(journal(count, same_attempt=same_attempt)), flush=True)

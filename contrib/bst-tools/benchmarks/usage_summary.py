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
"""Measure selected witnesses at replay return and peak memory during review."""

import gc
import io
import json
import tracemalloc
from pathlib import Path
from time import perf_counter
from unittest.mock import patch

from bst_tools.tree import usage
from bst_tools.tree.model import read_snapshot
from bst_tools.tree.trace import encode
from bst_tools.tree.usage_review import collect

FIXTURES = Path(__file__).resolve().parents[1] / "tests/tree/contracts"
HEADER, START, LIB, TOOL, REQUEST, ACTION, INPUT, FINISH, STATS, END = [
    json.loads(line)
    for line in (FIXTURES / "usage-tool.jsonl").read_bytes().splitlines()
]


def journal(count, *, distinct=False, attempts=1, parallel=False):
    """Each active attempt owns one library path plus its generator paths."""
    stream = io.BytesIO()
    stream.write(encode(HEADER))

    def write(row, index):
        stream.write(encode(dict(row, attempt=index)))

    for index in range(1, attempts + 1):
        write(START, index)
        write(LIB, index)
        if distinct:
            for start in range(0, count, 512):
                paths = [
                    f"/bin/generator-{i}" for i in range(start, min(start + 512, count))
                ]
                write(dict(TOOL, paths=paths), index)
        else:
            write(TOOL, index)
        write(REQUEST, index)
        write(ACTION, index)
        if distinct:
            for i in range(count):
                write(dict(INPUT, path=f"/bin/generator-{i}"), index)
        else:
            stream.write(encode(dict(INPUT, attempt=index)) * count)
        if not parallel:
            write(FINISH, index)
    if parallel:
        for index in range(1, attempts + 1):
            write(FINISH, index)
    stream.write(encode(STATS))
    stream.write(encode(END))
    return stream


def measure(graph, stream, summary):
    retained = 0
    replay = usage.replay

    def counted(*args, **kwargs):
        nonlocal retained
        result = replay(*args, **kwargs)
        for item in result["attempts"]:
            retained += len(item.get("inputs", ())) + len(item.get("file_events", ()))
        return result

    stream.seek(0)
    with patch.object(usage, "replay", counted):
        gc.collect()
        tracemalloc.start()
        try:
            start = perf_counter()
            if summary:
                result = collect(graph, "app.bst", [stream])
            else:
                result = usage.analyze(stream, graph=graph, consumer="app.bst")
            elapsed = perf_counter() - start
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
    for attempt in result["attempts"]:
        statuses = attempt.get("providers")
        if not summary:
            statuses = {
                row["provider"]: row["status"] for row in attempt["dependencies"]
            }
        assert statuses == {"lib.bst": "unobserved", "tool.bst": "observed"}
    if summary:
        assert result["eligible"] == ["lib.bst"]
    return {
        "projection": "summary" if summary else "full",
        "retained_inputs": retained,
        "peak_bytes": peak,
        "result_bytes": len(json.dumps(result, sort_keys=True)),
        "ms": round(elapsed * 1000, 2),
    }


def compare(graph, count, *, distinct=False, attempts=1, parallel=False):
    active = attempts if parallel else 1
    workload = {
        "inputs": count * attempts,
        "distinct": distinct,
        "attempts": attempts,
        "max_active": active,
        "max_active_paths": active * (1 + (count if distinct else 1)),
    }
    with journal(
        count, distinct=distinct, attempts=attempts, parallel=parallel
    ) as stream:
        workload["journal_bytes"] = stream.tell()
        for summary in (False, True):
            metrics = measure(graph, stream, summary)
            assert metrics["retained_inputs"] == (0 if summary else count * attempts)
            print(json.dumps({**workload, **metrics}), flush=True)


if __name__ == "__main__":
    graph = read_snapshot(FIXTURES / "usage-graph.json")
    for distinct in (False, True):
        for count in (100, 10_000, 100_000):
            compare(graph, count, distinct=distinct)
    for parallel in (False, True):
        compare(graph, 1250, distinct=True, attempts=8, parallel=parallel)

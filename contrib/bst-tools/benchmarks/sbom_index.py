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
"""Run with the installed bst-tools wheel. Timings exclude fixture generation and interpreter startup."""

import argparse
import hashlib
import json
import resource
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from bst_tools.core.json_input import Budget
from bst_tools.tree.sbom import inventory_digest
from bst_tools.tree.sbom_index import open_index
from bst_tools.tree.sbom_search import read_report, search


def digest(name):
    return hashlib.sha256(name.encode()).hexdigest()


def generate(directory, count, size):
    for image in range(count):
        files = []
        for number in range(size):
            name = f"{image}/{number}"
            files.append(
                {
                    "path": f"/data/{number:06d}",
                    "sha256": digest(name),
                    "size": len(name),
                    "type": "file",
                    "mode": 420,
                    "uid": 0,
                    "gid": 0,
                    "elf": False,
                }
            )
        report = {
            "format_version": 1,
            "query": "sbom",
            "files": files,
            "inventory_sha256": inventory_digest(files),
            "profile": None,
            "requirements": [],
            "members": [],
            "transforms": [],
            "coverage": {"elf": None, "unaudited": [], "unresolved": 0, "unmatched_members": 0},
        }
        (directory / f"{image}.json").write_text(json.dumps(report))


def measure(directory, shape, count, mode):
    db = directory / "cache.sqlite"
    target = digest("0/0")
    budget = Budget()
    first = None
    postings = 0
    ingestion = 0

    def reports(index):
        nonlocal first, postings, ingestion
        for i in range(count):
            path = directory / f"{0 if shape == 'shared' else i}.json"
            started = time.perf_counter()
            report = index.native(str(i), path, budget, target, None) if index else read_report(path, budget)
            ingestion += time.perf_counter() - started
            postings += len(report["files"])
            yield str(i), report
            # The first image always contains the provider. search requests
            # the next item only after completing that image's result.
            if first is None:
                first = time.perf_counter() - start

    start = time.perf_counter()
    with open_index(None if mode == "direct" else db, "native") as index:
        result = search(reports(index), provider=target)
    elapsed = time.perf_counter() - start
    assert sum(len(row["matches"]) for row in result["images"]) == (count if shape == "shared" else 1)
    if index:
        assert index.stats["imported"] == (0 if mode == "warm" else 1 if shape == "shared" else count)
        assert index.stats["postings"] == postings
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return {
        "ms": elapsed * 1000,
        "ingest_ms": ingestion * 1000,
        "first_ms": first * 1000,
        "rss_mib": peak / (1024**2 if sys.platform == "darwin" else 1024),
        "postings": postings,
        "expanded_bytes": 0,
        "index_bytes": db.stat().st_size if index else 0,
        "answer": digest(json.dumps(result, sort_keys=True)),
    }


def run(shape, count, size, repeats):
    results = {mode: [] for mode in ("direct", "cold", "warm")}
    with tempfile.TemporaryDirectory() as folder:
        generate(Path(folder), 1 if shape == "shared" else count, size)
        for _ in range(repeats):
            (Path(folder) / "cache.sqlite").unlink(missing_ok=True)
            for mode, measurements in results.items():
                output = subprocess.check_output(
                    [sys.executable, __file__, "--worker", folder, shape, str(count), mode]
                )
                measurements.append(json.loads(output))
    assert len({m.pop("answer") for values in results.values() for m in values}) == 1
    for mode, values in results.items():
        row = {k: round(statistics.median(v[k] for v in values), 3) for k in values[0]}
        print(json.dumps({"shape": shape, "images": count, "files": size, "mode": mode, **row}), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", nargs=4, help=argparse.SUPPRESS)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--files", type=int, default=250)
    args = parser.parse_args()
    if args.worker:
        root, workload, n, phase = args.worker
        print(json.dumps(measure(Path(root), workload, int(n), phase)))
    elif args.repeats < 1 or args.files < 1:
        parser.error("Use positive --repeats and --files")
    else:
        for workload in ("tiny", "shared", "disjoint"):
            for n in (1, 10, 100):
                run(workload, n, 1 if workload == "tiny" else args.files, args.repeats)

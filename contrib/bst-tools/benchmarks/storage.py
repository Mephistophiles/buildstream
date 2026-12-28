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
"""Benchmark full snapshot reads, graph-only queries and a series in isolated processes."""

import argparse
import json
import resource
import subprocess
import sys
import tempfile
from pathlib import Path
from time import perf_counter

from bst_tools.tree.headless import query_graph
from bst_tools.tree.model import Graph, read_snapshot, write_snapshot
from bst_tools.tree.provenance import leaf_paths, lookup
from bst_tools.tree.trends import trends


def example(count, revision):
    names = [f"project.bst:packages/component-{i:06}.bst" for i in range(count)]
    nodes, edges, details, provenance = {}, {}, {}, {}
    for i, name in enumerate(names):
        changed = i < 10
        key = f"{i:056x}{revision if changed else 0:08x}"
        flag = f"-O{revision % 3}" if changed else "-O2"
        nodes[name] = {"kind": "manual", "key": key, "workspace": False, "source_info": None}
        if i:
            edges[names[(i - 1) // 4], name] = frozenset(["build", "run"] if i % 2 else ["run"])
        data = details[name] = {
            "config": {"build-commands": ["cmake -G Ninja .", "ninja"]},
            "env": {"CFLAGS": flag},
            "vars": {"flags": flag, "prefix": "/usr"},
            "public": {},
        }
        entries = []
        for line, path in enumerate(leaf_paths(data), 1):
            value = lookup(data, path)[1]
            origin = {"file": name, "line": line, "column": 4}
            raw = "%{flags}" if path == "/env/CFLAGS" else value
            entries.append(
                {
                    "path": path,
                    "raw": raw,
                    "value": value,
                    "value_available": True,
                    "origin": origin,
                    "references": [{"variable": "flags", "path": "/vars/flags"}] if path == "/env/CFLAGS" else [],
                    "history": [
                        {
                            "state": "overridden",
                            "operation": "define",
                            "origin": {"file": "project.conf", "line": 6, "column": 2},
                            "raw": None,
                        },
                        {"state": "effective", "operation": "define", "raw": raw, "origin": origin},
                    ],
                }
            )
        provenance[name] = {"element": name, "entries": entries, "history_available": True}
    return Graph(
        [names[0]], nodes, edges, {"strict": True}, details, provenance, cache_state=dict.fromkeys(names, "buildable")
    )


def measure(action, paths):
    start = perf_counter()
    if action == "pair":
        first, second = map(read_snapshot, paths[:2])
        result = len(first.nodes) + len(second.nodes)
    elif action == "path":
        g = read_snapshot(paths[0], level="graph")
        result = len(
            query_graph(
                g, "path", source=g.targets[0], element=max(g.nodes.keys() - set(g.targets), default=g.targets[0])
            )["paths"]
        )
    else:
        result = len(trends(paths)["intervals"])
    return {
        "ms": round((perf_counter() - start) * 1000, 1),
        "peak_mib": round(
            resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1024**2 if sys.platform == "darwin" else 1024), 1
        ),
        "result": result,
    }


def benchmark(paths):
    result = {"files": len(paths), "bytes": sum(Path(p).stat().st_size for p in paths)}
    for action in ("pair", "path", "series"):
        raw = subprocess.check_output([sys.executable, __file__, "--measure", action, *paths])
        result[action] = json.loads(raw)
    return result


def compare(directory, args):
    # Generate the inputs separately so worker peak RSS excludes the generator.
    subprocess.check_call(
        [
            sys.executable,
            __file__,
            "--prepare",
            directory,
            "--size",
            str(args.size),
            "--count",
            str(args.count),
            *args.paths,
        ]
    )
    results = {}
    for suffix in ("json", "json.gz", "bstsnap"):
        results[suffix] = benchmark(sorted(Path(directory).glob(f"*.{suffix}")))
    for action in ("pair", "path", "series"):
        if len({r[action]["result"] for r in results.values()}) != 1:
            raise ValueError(f"{action} results disagree between storage formats")
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="*")
    parser.add_argument("--measure", choices=["pair", "path", "series"], help=argparse.SUPPRESS)
    parser.add_argument("--compare", action="store_true", help="Re-encode supplied files in each format")
    parser.add_argument("--prepare", help=argparse.SUPPRESS)
    parser.add_argument("--size", type=int, default=1000)
    parser.add_argument("--count", type=int, default=12)
    args = parser.parse_args()
    if args.measure:
        print(json.dumps(measure(args.measure, args.paths)))
    elif len(args.paths) == 1:
        parser.error("Provide at least two snapshots in chronological order")
    elif not args.paths and (args.size < 2 or args.count < 2):
        parser.error("Both size and count must be at least two")
    elif args.prepare:
        for i in range(len(args.paths) or args.count):
            graph = read_snapshot(args.paths[i]) if args.paths else example(args.size, i)
            for suffix in ("json", "json.gz", "bstsnap"):
                write_snapshot(graph, Path(args.prepare) / f"{i:08}.{suffix}")
    elif args.paths and not args.compare:
        print(json.dumps(benchmark(args.paths)))
    else:
        with tempfile.TemporaryDirectory() as tmp:
            print(json.dumps(compare(tmp, args)))


if __name__ == "__main__":
    main()

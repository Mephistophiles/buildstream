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
"""Check logical sizes against direct traversal independent of the production walkers."""

import itertools
import random
import tracemalloc

import pytest

from bst_tools.tree.model import Graph
from bst_tools.tree.size import size_report


def reference(graph, manifests, errors):
    roots = set(graph.targets)
    skipped = {name for name, node in graph.nodes.items() if node["kind"] in ("stack", "junction")}

    def closure(start):
        # Apply the initial build hop separately. Even if it comes back to
        # start, the runtime traversal must expand start again.
        build = graph.scope == "build" and start in roots
        found = {b for (a, b), kinds in graph.edges.items() if a == start and "build" in kinds} if build else {start}
        while True:
            expanded = found | {
                b for (a, b), kinds in graph.edges.items() if a in found and (graph.scope == "all" or "run" in kinds)
            }
            if expanded == found:
                return found | {start}
            found = expanded

    def metrics(names):
        names = set(names) - skipped
        missing = sorted(names - manifests.keys())
        files = [
            entry
            for name in names
            if name in manifests
            for entry in manifests[name].values()
            if entry["type"] in ("file", "hardlink")
        ]
        total = sum(entry["size"] for entry in files)
        unique = sum({entry["sha256"]: entry["size"] for entry in files}.values())
        return {
            "file_bytes": None if missing else total,
            "known_file_bytes": total,
            "content_unique_bytes": None if missing else unique,
            "known_content_unique_bytes": unique,
            "regular_file_paths": len(files),
            "missing": missing,
        }

    closures = {name: closure(name) for name in graph.nodes}
    total = metrics(graph.nodes)
    root_rows = []
    for root in sorted(roots):
        others = set().union(*(closures[r] for r in roots - {root}))
        root_rows.append(
            {
                "element": root,
                "closure": metrics(closures[root]),
                "exclusive": metrics(closures[root] - others),
            }
        )
    return {
        "format_version": 1,
        "query": "size",
        "scope": graph.scope,
        "total": total,
        "roots": root_rows,
        "elements": [
            {
                "element": name,
                "kind": graph.nodes[name]["kind"],
                "key": graph.nodes[name]["key"],
                "own": metrics([name]),
                "closure": metrics(closures[name]),
            }
            for name in sorted(graph.nodes)
        ],
        "coverage": {
            "complete": not errors and not total["missing"],
            "missing": total["missing"],
            "errors": errors,
            "skipped": sorted(skipped),
        },
        "notes": [
            "Logical file bytes count regular and hardlink paths; symlink bodies, directories and archive headers are excluded.",
            "Content-unique bytes deduplicate full-file SHA-256, not CAS chunks, compressed data or installed filesystem blocks.",
            "Closures follow the selected visible graph. Root-exclusive sizes exclude elements reachable from other requested roots.",
            "No staging winner, split-rule result, integration effect or reclaimable CAS disk space is inferred.",
        ],
    }


@pytest.mark.parametrize("scope", ["run", "build", "all"])
def test_generated_size_reports(scope):
    rng = random.Random(63)
    names = list("abcdefghij")
    for i in range(120):
        nodes = {n: {"kind": rng.choice(["manual"] * 6 + ["stack", "junction"]), "key": n} for n in names}
        edges = {}
        for j, name in enumerate(names):
            # Mix chains, diamonds, disconnected components, cycles and self-loops.
            candidates = names if i % 2 else names[j + 1 :]
            for child in rng.sample(candidates, min(len(candidates), rng.randrange(2 if i % 3 == 0 else 5))):
                edges[name, child] = frozenset(rng.choice([["build"], ["run"], ["build", "run"]]))
        roots = rng.sample(names, rng.randint(1, 6))
        graph = Graph(roots + roots[:1], nodes, edges, {}).scoped(scope)
        manifests = {}
        for name in sorted(graph.nodes):
            if rng.random() < 0.2:
                continue
            size = rng.randrange(4)
            manifests[name] = {
                "file": {"type": "file", "size": size, "sha256": str(size)},
                "link": {"type": "hardlink", "size": size, "sha256": str(size)},
                "ignored": {"type": "symlink"},
            }
        errors = [{"element": roots[0], "message": "unavailable"}] if i % 5 == 0 else []
        assert size_report(graph, manifests, errors) == reference(graph, manifests, errors), i


def test_build_revisit_keeps_runtime_suffix_and_counts_root_once():
    graph = Graph(
        ["app", "sdk"],
        {n: {"kind": "manual", "key": n} for n in ("app", "sdk", "tool", "lib")},
        {
            ("app", "tool"): frozenset(["build"]),
            ("sdk", "tool"): frozenset(["build"]),
            ("tool", "app"): frozenset(["run"]),
            ("app", "lib"): frozenset(["run"]),
        },
        {},
    ).scoped("build")
    manifests = {n: {"file": {"type": "file", "size": 3, "sha256": "same"}} for n in graph.nodes}
    report = size_report(graph, manifests)
    assert report == reference(graph, manifests, [])
    app, sdk = report["roots"]
    assert app["closure"]["file_bytes"] == 9
    assert app["exclusive"]["file_bytes"] == 0
    assert sdk["exclusive"]["file_bytes"] == 3


@pytest.mark.parametrize("shared", [True, False])
@pytest.mark.parametrize("size", [250, 500, 1000, 2000])
def test_chain_work_is_linear(shared, size):
    visits = scans = 0

    class Rows(dict):
        def __getitem__(self, name):
            nonlocal visits
            visits += 1
            return super().__getitem__(name)

    class Manifest(dict):
        def values(self):
            nonlocal scans
            scans += 1
            return super().values()

    roots = [f"app{i}" for i in range(size)]
    libs = [f"lib{i}" for i in range(size)]
    nodes = {name: {"kind": "manual", "key": name} for name in roots + libs}
    edges = {(root, libs[0 if shared else i]): frozenset(["build"]) for i, root in enumerate(roots)}
    if shared:
        edges.update({(a, b): frozenset(["run"]) for a, b in itertools.pairwise(libs)})
    graph = Graph(roots, nodes, edges, {}, scope="build")
    adjacency = graph.adjacency
    graph.adjacency = lambda: Rows(adjacency())
    manifests = {n: Manifest(file={"type": "file", "size": 1, "sha256": n}) for n in nodes}
    # With complete manifests both the input and the report are linear.
    # Leave room for interpreter differences, but reject a retained set per
    # root (over 250 MiB at 2,000 roots on CPython 3.12).
    trace = not tracemalloc.is_tracing()
    if trace:
        tracemalloc.start()
    try:
        report = size_report(graph, manifests)
        if trace:
            assert tracemalloc.get_traced_memory()[1] < 8192 * len(nodes)
    finally:
        if trace:
            tracemalloc.stop()
    assert visits <= 3 * len(nodes)
    assert scans <= 5 * len(nodes)
    assert report["total"]["content_unique_bytes"] == len(nodes)
    assert len(report["roots"]) == size and len(report["elements"]) == 2 * size
    for row in report["roots"]:
        assert row["exclusive"]["file_bytes"] == (1 if shared else 2)
        assert row["closure"]["content_unique_bytes"] == (size + 1 if shared else 2)

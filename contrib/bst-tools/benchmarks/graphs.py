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
"""Measure one snapshot pair per process. See benchmarks/README.md."""

import argparse
import asyncio
import gc
import json
import resource
import sys
import tempfile
from pathlib import Path
from time import perf_counter

from bst_tools.tree.headless import query_graph, render_graph
from bst_tools.tree.model import Graph, read_snapshot, write_snapshot
from bst_tools.tree.semantic import SemanticDiff


def generate(size, paths):
    # Two four-way trees. Both targets reach both branches. Swap the
    # build and runtime roles of the first branch between the targets.
    prefix = "integration-sdk.bst:components/architecture/aarch64/production/"
    targets = [prefix + name for name in ("image.bst", "runtime.bst")]
    names = [prefix + f"packages/component-{i:06}.bst" for i in range(size - 2)]
    nodes = {
        name: {"kind": "manual", "key": f"{i:064x}", "source_info": None, "workspace": False}
        for i, name in enumerate(targets + names)
    }
    run = frozenset(["run"])
    edges = {}
    for i in range(2, len(names)):
        # Keep the two branches separate by parity, with shared dependencies within each.
        parent = 2 * ((i - 2) // 8) + i % 2
        edges[names[parent], names[i]] = run
        if parent >= 2 and i % 4 < 2:
            edges[names[parent - 2], names[i]] = run
    for side, path in enumerate(paths):
        for i, target in enumerate(targets):
            edges[target, names[0]] = run if i == side else frozenset(["build"])
            edges[target, names[1]] = run
        write_snapshot(Graph(targets, nodes, edges, {"strict": True}), path)


def elapsed(start):
    return round((perf_counter() - start) * 1000, 1)


async def measure_ui(model, combined, term, size):
    from textual.app import App
    from textual.widgets import DataTable, Input, Select

    from bst_tools.tree.closure_tui import ClosureDiffApp
    from bst_tools.tree.semantic_tui import SemanticScreen

    class Host(App):
        async def on_mount(self):
            await self.push_screen(SemanticScreen(model))

    app = Host() if combined else ClosureDiffApp(model)
    result = {}
    start = perf_counter()
    async with app.run_test(size=size) as pilot:
        await pilot.pause()
        result["open_ms"] = elapsed(start)
        screen = app.screen
        search = screen.query_one(Input)
        target = screen.query_one("#sem-target" if combined else "#target", Select)
        table = screen.query_one(DataTable)
        result["mounted_rows"] = table.row_count
        for key, value in (("filter", term), ("clear", "")):
            start = perf_counter()
            search.value = value
            await pilot.pause()
            result[key + "_ms"] = elapsed(start)
            if value:
                result["filtered_rows"] = table.row_count
        if len(model.targets) > 1:
            start = perf_counter()
            target.value = model.targets[1]
            await pilot.pause()
            result["switch_ms"] = elapsed(start)
    return result


async def measure_browser(graph, term, size):
    from textual.widgets import Input

    from bst_tools.tree.tui import Explorer

    app = Explorer(graph=graph)
    start = perf_counter()
    async with app.run_test(size=size) as pilot:
        await pilot.pause()
        result = {"open_ms": elapsed(start)}
        app.action_search()
        search = app.query_one(Input)
        search.value = term
        await pilot.pause()
        start = perf_counter()
        await search.action_submit()
        await pilot.pause()
        result["search_ms"] = elapsed(start)
        result["matches"] = len(app.matches)
        if app.matches:
            start = perf_counter()
            await app.action_next_match(1)
            await pilot.pause()
            result["next_ms"] = elapsed(start)
    return result


def measure_series(path):
    """Stress a full key change and a revert, including snapshot I/O."""
    from bst_tools.tree.trends import trends

    with tempfile.TemporaryDirectory() as directory:
        changed = Path(directory) / "changed.json"
        graph = read_snapshot(path)
        timings = [{"element": n, "seconds": 1} for n in graph.nodes]
        for i, node in enumerate(graph.nodes.values()):
            node["key"] = f"{i + len(graph.nodes):064x}"
        write_snapshot(graph, changed)
        del graph
        gc.collect()
        start = perf_counter()
        report = trends([path, changed, path], history=timings)
        duration = elapsed(start)
        assert report["summary"]["count"] == 2 * len(timings)
        print(json.dumps({"series_ms": duration, **report["summary"]}))


def measure(paths, args):
    start = perf_counter()
    old, new = map(read_snapshot, paths)
    result = {"nodes": len(old.nodes), "edges": len(old.edges), "read_pair_ms": elapsed(start)}
    if args.optimize:
        from bst_tools.tree.optimize import optimize

        timings = [{"element": n, "seconds": 1} for n in old.nodes]
        start = perf_counter()
        result["optimization"] = optimize(old, history=timings)["summary"]
        result["optimization_ms"] = elapsed(start)
        del timings
    start = perf_counter()
    output = render_graph(query_graph(old, "tree"))
    result["tree_ms"] = elapsed(start)
    result["tree_lines"] = output.count("\n") + 1
    del output
    start = perf_counter()
    model = SemanticDiff(old, new)
    result["index_ms"] = elapsed(start)
    start = perf_counter()
    report = model.report(limit=10)
    result["summary_ms"] = elapsed(start)
    result["targets"] = len(report["targets"])
    if model.targets:
        result["rows"] = sum(
            count
            for role in ("build", "run")
            for category, count in model.counts(model.targets[0], role).items()
            if category != "unchanged"
        )
    for view in args.views:
        gc.collect()
        size = (args.width, args.height)
        if view == "browser":
            result[view] = asyncio.run(measure_browser(old, args.search, size))
        else:
            result[view] = asyncio.run(measure_ui(model, view == "combined", args.search, size))
    result["peak_mib"] = round(
        resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1024**2 if sys.platform == "darwin" else 1024), 1
    )
    print(json.dumps(result))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--size", type=int)
    source.add_argument("--snapshots", nargs=2, metavar=("BEFORE", "AFTER"))
    parser.add_argument("--series", action="store_true", help="Measure a generated three-snapshot series only")
    parser.add_argument("--optimize", action="store_true", help="Time dependency rankings with one sample per node")
    parser.add_argument("--search", default="component-00000")
    parser.add_argument("--width", type=int, default=80)
    parser.add_argument("--height", type=int, default=24)
    parser.add_argument("--views", nargs="*", choices=["closure", "combined", "browser"], default=["closure", "combined"])
    args = parser.parse_args()
    if args.series and (args.snapshots or args.optimize):
        parser.error("--series requires --size and runs separately from --optimize")
    if args.snapshots:
        measure(args.snapshots, args)
    else:
        if args.size < 4:
            parser.error("--size must be at least four")
        with tempfile.TemporaryDirectory() as directory:
            paths = [Path(directory) / name for name in ("old.json", "new.json")]
            generate(args.size, paths)
            gc.collect()
            if args.series:
                measure_series(paths[0])
            else:
                measure(paths, args)


if __name__ == "__main__":
    main()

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
"""Exercise real bst show, YAML history and review timing on a disposable example project."""

import argparse
import asyncio
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from time import perf_counter

from graphs import elapsed, measure_ui
from textual.widgets import Input, Select

from bst_tools.tree.adapter import capture
from bst_tools.tree.lint import check, policy
from bst_tools.tree.model import read_snapshot, write_snapshot
from bst_tools.tree.review_tui import ReviewApp
from bst_tools.tree.semantic import SemanticDiff


def snapshots(directory, count):
    project = directory / "project"
    source = Path(__file__).resolve().parents[3] / "doc/examples/first-project"
    shutil.copytree(source, project, ignore=shutil.ignore_patterns(".bst"))
    elements = project / "elements"
    targets = ["image.bst", "sdk.bst"]
    names = [f"packages/component-{i:06}.bst" for i in range(count)]
    (elements / "packages").mkdir()
    for name in names:
        (elements / name).write_text(
            "kind: manual\nruntime-depends:\n- hello.bst\n"
            'environment:\n  CFLAGS: "%{review-flags}"\n'
            "config:\n  build-commands:\n  - echo %{review-flags}\n"
        )
    config = project / "project.conf"
    base = config.read_text()
    for side, flags in enumerate(("-O2", "-O0")):
        config.write_text(base + f"\nvariables:\n  review-flags: {flags}\n")
        for number, root in enumerate(targets):
            section = "runtime-depends" if number == side else "build-depends"
            (elements / root).write_text(f"kind: manual\n{section}:\n" + "".join(f"- {n}\n" for n in names))
        path = directory / f"snapshot-{side}.json"
        graph = capture(targets, str(project), provenance=True, history=True)
        assert graph.details[names[0]]["env"]["CFLAGS"] == flags
        assert graph.provenance[names[0]]["history_available"]
        assert not check(graph, policy())["failed"]
        write_snapshot(graph, path)
        yield path


async def measure(pair):
    start = perf_counter()
    old, new = map(read_snapshot, pair)
    result = {"nodes": len(old.nodes), "pair_bytes": sum(p.stat().st_size for p in pair), "read_ms": elapsed(start)}
    model = SemanticDiff(old, new)
    assert model.counts("image.bst", "run")["removed"] > 0
    for view in ("closure", "combined"):
        result[view] = await measure_ui(model, view == "combined", "component-00000", (80, 24))
    start = perf_counter()
    app = ReviewApp(old, new, history=True)
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        result["review_open_ms"] = elapsed(start)
        start = perf_counter()
        app.query_one(Input).value = "component-000000"
        await pilot.pause()
        result["review_search_ms"] = elapsed(start)
        assert app.selected_name == "packages/component-000000.bst"
        app.query_one(Input).value = ""
        await pilot.pause()
        start = perf_counter()
        app.query_one("#review-target", Select).value = "sdk.bst"
        await pilot.pause()
        result["review_switch_ms"] = elapsed(start)
        assert app.target == "sdk.bst"
    print("Live project benchmark", json.dumps(result))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--components", type=int, default=200)
    args = parser.parse_args()
    if args.components < 1:
        parser.error("Supply a positive component count")
    with tempfile.TemporaryDirectory() as tmp:
        pair = list(snapshots(Path(tmp), args.components))
        script = Path(__file__).with_name("storage.py")
        storage = subprocess.check_output([sys.executable, script, "--compare", *pair], text=True)
        print("Live storage benchmark", storage.strip())
        asyncio.run(measure(pair))


if __name__ == "__main__":
    main()

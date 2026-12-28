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
import copy
import json
import random

import pytest
from .test_optimize import history
from .test_semantic import graph

from bst_tools.tree.model import write_snapshot
from bst_tools.tree.optimize import main
from bst_tools.tree.trends import trends


def snapshots(tmp_path, *graphs):
    paths = []
    for i, g in enumerate(graphs):
        path = tmp_path / f"2026-12-{i + 1:02}.json"
        write_snapshot(g, path)
        paths.append(path)
    return paths


def change(g, *elements, key="b"):
    new = copy.deepcopy(g)
    for n in elements:
        new.nodes[n]["key"] = key
    return new


def test_repeated_changes_revert_and_weekly_window(tmp_path, capsys):
    g = graph({("app", "tool"): ["build", "run"], ("tool", "base"): ["run"], ("app", "rare"): ["run"]})
    mid = change(g, "app", "base")
    last = change(g, "rare")
    paths = snapshots(tmp_path, g, mid, last, last)
    timings = history({"app": 10, "base": 2, "rare": 20})
    measured = trends(paths, history=timings, explain="base", remove_roles=[("app", "tool", "build")])
    assert measured["summary"]["serial_seconds"] == 44
    assert measured["rebuilds"][0] == {
        "element": "base",
        "changes": 2,
        "comparable": 3,
        "count": 4,
        "covered": 4,
        "known_seconds": 24,
        "serial_seconds": 24,
        "current": True,
    }
    assert measured["build_roles"][0]["serial_seconds"] == 20
    assert measured["scenario"]["avoided"]["serial_seconds"] == 20
    assert measured["intervals"][0]["explanation"]["elements"] == ["app", "base"]
    assert measured["intervals"][1]["avoided"]["elements"] == ["app"]
    assert "explanation" not in measured["intervals"][2]
    paths[-1] = paths[-1].rename(tmp_path / "2026-12-09.json")
    args = ["--series", *map(str, paths), "--days", "7", "--top", "1", "--target", "app", "--explain", "base"]
    assert main(args + ["--format", "json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["baseline"] == str(paths[1]) and data["span_days"] == 7
    assert data["summary"]["count"] == 3 and data["summary"]["changed_dependencies"] == 2
    assert len(data["rebuilds"]) == 1 and data["rebuilds"][0]["changes"] == 1
    assert main(args) == 0
    output = capsys.readouterr().out
    assert "1/2 changes" in output and "No history" in output


def test_overlapping_causes_diamond_and_competing_changes(tmp_path):
    g = graph(
        {
            ("app", "a"): ["build", "run"],
            ("app", "b"): ["build", "run"],
            ("a", "lib"): ["build"],
            ("b", "lib"): ["build"],
            ("sdk", "lib"): ["build"],
        },
        targets=["app", "sdk"],
    )
    shared = change(g, *g.nodes)
    paths = snapshots(tmp_path, g, shared)
    result = trends(paths, explain="lib", remove_roles=[("app", "a", "build")])
    assert result["summary"]["count"] == result["rebuilds"][0]["count"] == 5
    assert result["intervals"][0]["explanation"]["elements"] == sorted(g.nodes)
    assert result["scenario"]["avoided"]["count"] == 0
    assert all(r["from"] != "app" for r in result["build_roles"])
    combined = trends(paths, remove_roles=[("app", "a", "build"), ("app", "b", "build")])
    assert combined["intervals"][0]["avoided"]["elements"] == ["app"]
    assert trends(paths, remove=["lib"])["scenario"]["avoided"]["count"] == 5
    shared.nodes["b"]["source_info"] = [{"ref": "independent"}]
    result = trends(snapshots(tmp_path, g, shared), explain="lib", remove_edges=[("a", "lib"), ("b", "lib")])
    assert result["intervals"][0]["explanation"]["elements"] == ["a", "lib", "sdk"]
    assert result["intervals"][0]["avoided"]["elements"] == ["a"]


def test_missing_keys_new_routes_and_partial_measurements(tmp_path):
    g = graph({("app", "tool"): ["build"], ("tool", "lib"): ["run"], ("app", "old"): ["run"]})
    g.nodes["old"]["key"] = None
    mid = change(g, "app", "lib", "old")
    new = change(mid, "app", "lib", key="c")
    del new.edges["app", "old"]
    new.nodes["added"] = dict(new.nodes["app"])
    new.edges["tool", "added"] = frozenset(["run"])
    paths = snapshots(tmp_path, g, mid, new)
    result = trends(paths, explain="lib", history=history({"lib": 0}), remove=["old"])
    first, second = result["intervals"]
    assert first["unresolved"] == 1 and first["count"] == 2
    assert first["known_seconds"] == 0 and first["serial_seconds"] is None
    assert first["explanation"]["missing"] == ["app"]
    assert second["removed"] == second["added"] == 1
    assert second["explanation"]["elements"] == ["lib"]
    assert result["summary"]["covered"] == 2
    assert result["build_roles"][0]["intervals"] == 1
    assert result["scenario"]["avoided"]["count"] == 0


def test_details_local_edits_and_missing_staged_keys_block_credit(tmp_path):
    g = graph({("app", "tool"): ["build"], ("tool", "lib"): ["run"]})
    g.details = {n: {k: {} for k in ("config", "vars", "env", "public")} for n in g.nodes}
    mid = change(g, "app", "lib")
    mid.details["app"]["vars"]["arch"] = "new"
    last = change(mid, "app", "lib", key="c")
    last.nodes["tool"]["key"] = None
    result = trends(snapshots(tmp_path, g, mid, last), explain="lib")
    assert result["details_complete"]
    assert result["build_roles"] == []
    assert result["rebuilds"][0]["count"] == 2
    assert result["summary"]["count"] == 4


def test_series_validation(tmp_path, capsys):
    g = graph({("app", "lib"): ["build"]})
    paths = snapshots(tmp_path, g, g)
    args = ["--series", *map(str, paths)]
    for invalid in (
        args + ["--check"],
        args + ["-j", "2"],
        args + ["--target", "missing"],
        args + ["--remove-role", "app", "lib", "run"],
        args + ["--remove", "app"],
        args + ["--explain", "bad"],
        args + ["-C", "."],
        ["--series", str(paths[0])],
        ["--series", "x", "y", "--days", "7"],
        ["--days", "7", "--snapshot", str(paths[0])],
        ["--series", *map(str, reversed(paths))],
    ):
        assert main(invalid) == 2
        assert capsys.readouterr().out == ""
    other = copy.deepcopy(g)
    other.targets.append("lib")
    with pytest.raises(ValueError, match="targets differ"):
        trends(snapshots(tmp_path, g, other))
    assert trends(paths, ["app"])["summary"]["count"] == 0
    for field, value in (("strict", False), ("options", {"arch": "arm"}), ("bst_version", "different")):
        other = copy.deepcopy(g)
        other.metadata[field] = value
        with pytest.raises(ValueError, match="2026-12-02"):
            trends(snapshots(tmp_path, g, other))


def test_random_stabilization_against_repeated_recomputation(tmp_path):
    rng = random.Random(127)
    names = list("abcdefghij")
    for _ in range(50):
        edges = {
            (a, b): rng.choice([["run"], ["build"], ["build", "run"]])
            for i, a in enumerate(names)
            for b in names[i + 1 :]
            if rng.random() < 0.3
        }
        g = graph(edges, targets=names)
        changed = {n for n in names if rng.random() < 0.7}
        paths = snapshots(tmp_path, g, change(g, *changed))
        samples = {n: 1 << i for i, n in enumerate(names)}
        result = trends(paths, history=history(samples), limit=None)
        inputs = {}
        runtime = {}
        for n in reversed(names):
            runtime[n] = {n}
            inputs[n] = {}
            for (p, c), roles in edges.items():
                if p != n:
                    continue
                if "run" in roles:
                    runtime[n] |= runtime[c]
                if "build" in roles:
                    inputs[n][c] = runtime[c] & changed

        def saved(stable=None, remove=None, *, inputs=inputs, changed=changed, samples=samples):
            active = set()
            for n in reversed(names):
                if n not in changed or n == stable:
                    continue
                if not any(inputs[n].values()) or any(
                    active & values for child, values in inputs[n].items() if (n, child) != remove
                ):
                    active.add(n)
            return sum(samples[n] for n in changed - active)

        assert {r["element"]: r["serial_seconds"] for r in result["rebuilds"]} == {
            n: saved(stable=n) for n in changed & {child for _, child in edges}
        }
        assert {(r["from"], r["to"]): r["serial_seconds"] for r in result["build_roles"]} == {
            edge: saved(remove=edge) for edge in edges if saved(remove=edge)
        }


def test_series_cli_replay_runtime_change_multiple_targets(tmp_path, capsys):
    g = graph({("app", "tool"): ["build"], ("tool", "lib"): ["run"], ("sdk", "lib"): ["build"]}, targets=["app", "sdk"])
    first, second = snapshots(tmp_path, g, change(g, "app", "lib", "sdk"))
    path = tmp_path / "timings.json"
    path.write_text(json.dumps({"format_version": 1, "measurements": history({"app": 7, "sdk": 11, "lib": 3})}))
    args = [
        "--series",
        str(first),
        str(second),
        "--build-history",
        str(path),
        "--remove-role",
        "tool",
        "lib",
        "run",
        "--all",
    ]
    assert main(args + ["--format", "json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["summary"]["serial_seconds"] == 21
    assert result["scenario"]["avoided"]["serial_seconds"] == 7
    assert result["intervals"][0]["avoided"]["elements"] == ["app"]
    assert main(args + ["--target", "app"]) == 0
    text = capsys.readouterr().out
    assert "Combined removal estimate   2 jobs · 2 timed · 10s" in text
    assert "app, lib" in text

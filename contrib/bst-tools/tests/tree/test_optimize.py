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
import io
import json
import random
import sys

import pytest
from .test_semantic import graph

from bst_tools.tree.lint import check, policy
from bst_tools.tree.model import write_snapshot
from bst_tools.tree.optimize import main, optimize


def history(times):
    return [{"element": name, "seconds": seconds} for name, seconds in times.items()]


def project():
    return graph(
        {
            ("image", "tool"): ["build"],
            ("tool", "lib"): ["run"],
            ("tool", "bootstrap"): ["build"],
            ("image", "app"): ["run"],
            ("app", "lib"): ["build"],
            ("image", "lib"): ["build", "run"],
            ("other", "lib"): ["run"],
        },
        targets=["image", "other"],
    )


def test_rebuild_rank_roles_cost_and_lint_agreement():
    g = project()
    times = history({"image": 10, "tool": 2, "bootstrap": 1, "lib": 4, "app": 6, "other": 100})
    report = optimize(g, history=times, explain="lib", limit=None)
    assert report["rebuilds"][0] == {
        "element": "lib",
        "count": 3,
        "covered": 3,
        "known_seconds": 20,
        "serial_seconds": 20,
    }
    assert report["explanation"]["elements"] == ["app", "image", "lib"]
    assert {(r["from"], r["to"], r["role"]) for r in report["redundant"]} == {("image", "lib", "build")}
    assert report["redundant"][0]["alternative"] == ["image", "tool", "lib"]
    assert report["redundant"][0]["serial_seconds"] == 0
    lint = check(g, policy())
    assert lint["findings"][0]["path"] == report["redundant"][0]["alternative"]
    assert [(r["to"], r["serial_seconds"]) for r in report["cuts"]] == [("app", 6), ("tool", 3), ("bootstrap", 1)]
    assert optimize(g, ["image", "tool"], history=times)["summary"]["cuts"] == 2


def test_dual_role_downgrade_reduces_rebuild_and_critical_path_only():
    g = graph({("app", "tool"): ["build", "run"], ("tool", "base"): ["build"]})
    g.cache_state = dict.fromkeys(g.nodes, "cached")
    original = copy.deepcopy(g.as_dict())
    result = optimize(
        g,
        history=history({"app": 10, "tool": 7, "base": 2}),
        jobs=2,
        explain="base",
        remove_roles=[("app", "tool", "build")],
    )
    simulation = result["scenario"]
    assert simulation["before"]["serial_seconds"] == simulation["after"]["serial_seconds"] == 19
    assert simulation["critical_path_saved_seconds"] == simulation["scheduled_saved_seconds"] == 9
    assert simulation["avoided"]["serial_seconds"] == 0
    assert simulation["rebuild_avoided"]["elements"] == ["app"]
    assert simulation["rebuild_after"]["serial_seconds"] == 9
    assert original == g.as_dict()


def test_combined_removal_sharing_and_incomplete_history():
    g = graph({("app", "b"): ["build"], ("app", "c"): ["run"], ("b", "d"): ["run"], ("c", "d"): ["build"]})
    timings = history({"b": 3, "c": 0, "d": 7}) + history({"d": 11})
    r = optimize(g, history=timings, explain="d", remove_edges=[("app", "b"), ("app", "c")])
    assert [(v["to"], v["count"]) for v in r["cuts"]] == [("b", 1), ("c", 1)]
    assert r["explanation"]["serial_seconds"] is None
    assert r["explanation"]["missing"] == ["app"]
    assert r["explanation"]["known_seconds"] == 9
    scenario = r["scenario"]
    assert scenario["avoided"]["elements"] == ["b", "c", "d"]
    assert scenario["avoided"]["serial_seconds"] == 12
    assert scenario["critical_path_saved_seconds"] is None
    assert scenario["rebuild_after"]["count"] == 0
    assert scenario["rebuild_avoided"]["serial_seconds"] is None
    assert (
        optimize(g, ["app", "d"], history=timings, remove_edges=[("app", "b"), ("app", "c")])["scenario"]["avoided"][
            "serial_seconds"
        ]
        == 3
    )


def test_random_ranks_against_independent_repeated_traversal():
    rng = random.Random(68)
    names = list("abcdefghijkl")
    for _ in range(100):
        g = graph(
            {
                (a, b): rng.choice([["build"], ["run"], ["build", "run"]])
                for i, a in enumerate(names)
                for b in names[i + 1 :]
                if rng.random() < 0.25
            },
            targets=["a", "b", "e"],
            extra=names,
        )
        weights = {n: 1 << i for i, n in enumerate(names)}
        result = optimize(g, history=history(weights), limit=None)

        def closure(seeds, *, ignore=None, runtime=False, g=g):
            seen = set(seeds)
            while True:
                more = {
                    c
                    for (p, c), roles in g.edges.items()
                    if p in seen and (p, c) != ignore and (not runtime or "run" in roles)
                }
                if more <= seen:
                    return seen
                seen |= more

        selected = closure(g.targets)
        expected = {}
        for edge in g.edges:
            lost = selected - closure(g.targets, ignore=edge)
            if lost:
                expected[edge] = sum(weights[n] for n in lost)
        assert {(r["from"], r["to"]): r["serial_seconds"] for r in result["cuts"]} == expected
        inputs = {
            n: closure([child for (parent, child), k in g.edges.items() if parent == n and "build" in k], runtime=True)
            for n in selected
        }
        dependencies = {child for parent, child in g.edges if parent in selected}
        assert {r["element"] for r in result["rebuilds"]} == dependencies
        for row in result["rebuilds"]:
            affected = {row["element"]}
            while True:
                extra = {name for name in selected if inputs[name] & affected} - affected
                if not extra:
                    break
                affected |= extra
            assert row["serial_seconds"] == sum(weights[n] for n in affected)


def test_cli_stdin_limits_live_and_failures(tmp_path, monkeypatch, capsys):
    g = project()
    path = tmp_path / "graph.json"
    write_snapshot(g, path)
    monkeypatch.setattr(sys, "stdin", io.StringIO(path.read_text()))
    assert main(["--snapshot", "-", "--format", "json", "--top", "1", "--check"]) == 1
    result = json.loads(capsys.readouterr().out)
    assert len(result["cuts"]) == len(result["rebuilds"]) == 1
    assert result["rebuilds"][0]["serial_seconds"] is None
    args = ["--snapshot", str(path)]
    assert main(args + ["other", "--check"]) == 0
    assert "0/2 timed" in capsys.readouterr().out
    for extra in (
        ["bogus"],
        ["other", "--explain", "image"],
        ["other", "--remove-edge", "image", "lib"],
        ["-C", "."],
        ["--remove-role", "image", "tool", "run"],
        ["-j", "4"],
    ):
        assert main(args + extra) == 2
        assert capsys.readouterr().out == ""

    def live(targets, directory, options, **kwargs):
        assert (targets, directory, options) == (["link.bst"], "/project", [["arch", "aarch64"]])
        return g

    monkeypatch.setattr("bst_tools.tree.optimize.capture", live)
    assert main(["link.bst", "-C", "/project", "-o", "arch", "aarch64", "--remove-role", "image", "lib", "build"]) == 0
    assert "Cold work avoided   0 jobs" in capsys.readouterr().out


def test_deep_graph_and_unrelated_cycles():
    g = graph({(str(i), str(i + 1)): ["build"] for i in range(3000)}, targets=["0"], extra=["other"])
    g.edges["other", "other"] = frozenset(["run"])
    result = optimize(g, limit=1)
    assert result["rebuilds"][0]["count"] == 3001
    assert result["cuts"][0]["count"] == 3000
    with pytest.raises(ValueError, match="cycle"):
        optimize(g, ["other"])


def test_remove_every_route_and_protect_targets(tmp_path, capsys):
    g = project()
    path = tmp_path / "graph.json"
    write_snapshot(g, path)
    args = ["--snapshot", str(path), "--target", "image", "--target", "other", "--format", "json"]
    assert main([*args, "--remove", "lib", "--explain", "lib"]) == 0
    result = json.loads(capsys.readouterr().out)["scenario"]
    assert result["removed_elements"] == result["avoided"]["elements"] == ["lib"]
    assert result["rebuild_after"]["elements"] == []
    assert main([*args, "--remove", "other"]) == 2
    assert "selected target" in capsys.readouterr().err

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
import io
import json
import subprocess
import sys

import pytest
from .test_core import graph, node

from bst_tools.tree.adapter import capture
from bst_tools.tree.diff import compare, has_changes
from bst_tools.tree.headless import subset
from bst_tools.tree.impact import simulate
from bst_tools.tree.model import Graph, write_snapshot
from bst_tools.tree.plan import plan
from bst_tools.tree.plan_cli import main
from bst_tools.tree.snapshot import main as snapshot


def observed():
    g = graph()
    g.cache_state = dict.fromkeys(g.nodes, "buildable")
    return g


def timing(**times):
    return [{"element": name, "seconds": seconds} for name, seconds in times.items()]


def test_capture_states_in_same_report_and_normalize_roots(stub_bst):
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        if "--version" in args:
            output = "bst 2.8"
        elif "none" in args:
            output = "app.bst\n"
        else:
            output = args[args.index("--format") + 1]
            for field, value in {
                "name": "app.bst",
                "full-key": "a" * 64,
                "kind": "manual",
                "state": "fetch needed",
                "source-info": "[]",
                "workspaced": "",
                "build-deps": "[]",
                "runtime-deps": "[]",
                "config": "{}",
                "vars": "{}",
                "env": "{}",
                "public": "{}",
            }.items():
                output = output.replace("%{" + field + "}", value)
        return subprocess.CompletedProcess(args, 0, output)

    g = capture(["link.bst"], "/p", [("arch", "x86-64")], run=run, detailed=True, cache_state=True)
    assert g.cache_state == {"app.bst": "fetch needed"}
    assert g.format_version == 2 and g.details["app.bst"]["config"] == {}
    assert g.nodes["app.bst"]["key"] == "a" * 64
    assert len(calls) == 3 and all("--strict" in cmd and "/p" in cmd and "x86-64" in cmd for cmd in calls)
    assert all("show" in cmd or "--version" in cmd for cmd in calls)


def test_portable_and_independent_from_graph_diff():
    g = observed()
    assert "cache_state" not in graph().as_dict()
    assert Graph.from_dict(g.as_dict()).cache_state == g.cache_state
    assert not has_changes(compare(graph(), g))
    assert simulate(g, remove=["compiler.bst"]).cache_state is None
    assert simulate(g, remove_edges=[("app.bst", "compiler.bst")]).cache_state is None
    for reduced in (g.scoped("run"), subset(g, ["app.bst"], ["app.bst"])):
        assert set(Graph.from_dict(reduced.as_dict()).cache_state) == set(reduced.nodes)
    for bad in [None, [], {}, dict(g.cache_state, extra="cached"), dict.fromkeys(g.nodes, False)]:
        with pytest.raises(ValueError, match="cache_state"):
            Graph.from_dict(dict(g.as_dict(), cache_state=bad))


@pytest.mark.parametrize(
    "deps,build,cached",
    [
        ("none", set(), {"app.bst"}),
        ("run", {"sub:lib.bst"}, {"app.bst"}),
        ("build", {"sub:lib.bst"}, {"compiler.bst"}),
        ("all", {"sub:lib.bst", "bootstrap.bst"}, {"app.bst", "compiler.bst"}),
    ],
)
def test_cached_build_pruning_and_scope(deps, build, cached):
    g = observed()
    g.cache_state.update({"app.bst": "cached", "compiler.bst": "cached"})
    report = plan(g, deps=deps)
    assert set(report["build"]) == build and set(report["cached"]) == cached
    assert report["complete"]
    assert set(plan(g, cold=True)["build"]) == set(g.nodes)
    assert g.cache_state["app.bst"] == "cached"


def test_overlapping_roots_and_dual_role_are_staged_once():
    g = observed()
    g.edges["app.bst", "compiler.bst"] = frozenset({"run", "build"})
    g.cache_state["compiler.bst"] = "cached"
    result = plan(g, ["compiler.bst", "app.bst"], deps="none")
    assert result["build"] == ["sub:lib.bst", "app.bst"]
    assert result["cached"] == ["compiler.bst"]
    assert result["elements"]["sub:lib.bst"]["required_by"] == "compiler.bst"


def test_parallel_timing_observes_runtime_staging_without_serializing_runtime_siblings():
    g = observed()
    # compiler and its runtime lib can build in parallel. Both must finish before app.
    g.cache_state["bootstrap.bst"] = "cached"
    times = timing(**{"app.bst": 4, "compiler.bst": 7, "sub:lib.bst": 9})
    result = plan(g, history=times, jobs=2)["estimate"]
    assert result["serial_seconds"] == 20
    assert result["critical_path_seconds"] == result["scheduled_seconds"] == 13
    assert plan(g, history=times, jobs=1)["estimate"]["scheduled_seconds"] == 20
    g.cache_state["compiler.bst"] = "cached"
    assert plan(g, history=times, jobs=2)["estimate"]["scheduled_seconds"] == 13
    del g.edges["compiler.bst", "sub:lib.bst"]
    assert plan(g, history=times, jobs=2)["estimate"]["scheduled_seconds"] == 9
    assert plan(g, history=times[:1], jobs=2)["estimate"]["scheduled_seconds"] is None


def test_parallel_worker_limit_and_zero_duration():
    g = Graph(
        ["root"],
        {n: node() for n in ("root", "a", "b", "c", "d")},
        {("root", n): frozenset(["build"]) for n in "abcd"},
        {},
    )
    times = timing(root=1, a=4, b=4, c=0, d=3)
    result = plan(g, history=times, jobs=2, cold=True)["estimate"]
    assert (result["critical_path_seconds"], result["scheduled_seconds"], result["serial_seconds"]) == (5, 8, 12)


@pytest.mark.parametrize(
    "state,group",
    [
        ("no reference", "blocked"),
        ("failed", "blocked"),
        ("junction", "blocked"),
        ("inconsistent", "blocked"),
        ("waiting", "unknown"),
        ("future state", "unknown"),
    ],
)
def test_incomplete_plan_never_promises_a_total(state, group):
    g = observed()
    g.cache_state["app.bst"] = state
    result = plan(g, history=[], jobs=1, deps="none")
    assert not result["complete"] and result[group] == ["app.bst"]
    for field in ("scheduled_seconds", "serial_seconds", "critical_path_seconds"):
        assert result["estimate"][field] is None
    if state == "waiting":
        g.nodes["app.bst"]["key"] = "a" * 64
        assert plan(g)["complete"]
    if state == "failed":
        assert "app.bst" in plan(g, retry_failed=True)["build"]


def test_cycle_in_skipped_branch_is_harmless():
    g = observed()
    g.edges["bootstrap.bst", "bootstrap.bst"] = frozenset({"build"})
    g.cache_state["compiler.bst"] = "cached"
    assert plan(g)["complete"]
    with pytest.raises(ValueError, match="cycle"):
        plan(g, cold=True)


def test_live_options_snapshot_stdin_check_and_errors(tmp_path, monkeypatch, capsys):
    g = observed()
    g.cache_state = dict.fromkeys(g.nodes, "cached")

    def live(targets, directory, options, **kwargs):
        assert targets == ["link.bst"] and directory == "/p" and options == [["arch", "aarch64"]]
        assert kwargs["cache_state"] and kwargs["timeout"] == 42
        return g

    for command in ("snapshot", "plan_cli"):
        monkeypatch.setattr(f"bst_tools.tree.{command}.capture", live)
    args = ["link.bst", "-C", "/p", "--option", "arch", "aarch64", "--timeout", "42"]
    assert snapshot(args + ["--cache-state"]) == 0
    data = capsys.readouterr().out
    assert json.loads(data)["cache_state"] == g.cache_state
    assert main(args + ["--check", "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["cache_source"] == "live"
    monkeypatch.setattr(sys, "stdin", io.StringIO(data))
    assert main(["--snapshot", "-", "--check"]) == 0
    assert "2 cached" in capsys.readouterr().out
    old = tmp_path / "v1.json"
    write_snapshot(graph(), old)
    offline = ["--snapshot", str(old)]
    assert main(offline) == 2
    assert "--cache-state" in capsys.readouterr().err
    assert main([*offline, "--cold", "--check", "--format", "json"]) == 1
    assert json.loads(capsys.readouterr().out)["cache_source"] == "cold"
    for extra in (["-C", "."], ["missing.bst"], ["--jobs", "2"]):
        assert main([*offline, "--cold", *extra]) == 2
        assert not capsys.readouterr().out


def test_offline_history_and_partial_check(tmp_path, capsys):
    g = observed()
    g.cache_state["app.bst"] = "cached"
    path, history = tmp_path / "cache.json", tmp_path / "history.json"
    write_snapshot(g, path)
    history.write_text(json.dumps({"format_version": 1, "measurements": timing(**{"sub:lib.bst": 5})}))
    args = ["--snapshot", str(path), "--build-history", str(history), "-j", "2", "--check"]
    assert main(args) == 1
    assert "With 2 worker(s)   5s" in capsys.readouterr().out
    assert main([*args, "--format", "json"]) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["cache_source"] == "snapshot"
    assert result["build"] == ["sub:lib.bst"] and result["estimate"]["scheduled_seconds"] == 5
    g.cache_state["sub:lib.bst"] = "failed"
    write_snapshot(g, path)
    assert main(args) == 1
    assert "Incomplete plan" in capsys.readouterr().out

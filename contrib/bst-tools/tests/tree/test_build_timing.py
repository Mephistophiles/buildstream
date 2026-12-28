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
import random
import sys
from graphlib import TopologicalSorter

from .test_build_history import event, history
from .test_build_log import END, START
from .test_plan import observed

from bst_tools.tree.build_timing import analyze_runs, critical_path
from bst_tools.tree.model import write_snapshot
from bst_tools.tree.plan_cli import main


def fixture():
    graph = observed()
    graph.metadata["strict"] = True
    return graph


def pair(tmp_path, index, graph, text):
    snapshot = tmp_path / f"{index}.json"
    log = tmp_path / f"{index}.log"
    write_snapshot(graph, snapshot)
    log.write_text(text)
    return str(snapshot), str(log)


def session(times):
    return START + "".join(event(name, f"00:00:{duration:02d}") for name, duration in times.items()) + END


def stamp(seconds):
    seconds %= 86400
    return f"[{seconds // 3600:02}:{seconds // 60 % 60:02}:{seconds % 60:02}.000000]"


def timed(entries, elapsed, start=0):
    lines = []
    for name, begin, end, kind in entries:
        lines.append((begin, event(name, "--:--:--.------", kind, "START")))
        lines.append((end, event(name, f"00:00:{end - begin:02d}.000000", kind)))
    return (
        stamp(start)
        + START
        + "".join(stamp(start + second) + line for second, line in sorted(lines))
        + stamp(start + elapsed)
        + END.replace("00:01:04", f"00:00:{elapsed:02d}.000000")
    )


def test_staging_forecasts_and_rerun_savings(tmp_path, capsys):
    graph = fixture()
    graph.cache_state["bootstrap.bst"] = "cached"
    # Two branches join at the app. Shortening compiler by 6 only saves 1.
    times = {"compiler.bst": 10, "sub:lib.bst": 9, "app.bst": 4}
    first = pair(tmp_path, 1, graph, session(times))
    times["compiler.bst"] = 4
    second = pair(tmp_path, 2, graph, session(times))
    args = ["--run", *first, "--run", *second, "--check"]
    assert main(args + ["--format", "json"]) == 0
    a, b = json.loads(capsys.readouterr().out)["runs"]
    assert a["predicted"] is None and a["timeline"] is None
    assert a["observed"]["path"] == ["compiler.bst", "app.bst"]
    assert a["observed"]["seconds"] == 14
    assert a["observed"]["resolution_seconds"] == 1
    assert b["predicted"] == {"path": ["compiler.bst", "app.bst"], "seconds": 14}
    assert b["observed"]["path"] == ["sub:lib.bst", "app.bst"]
    assert b["prediction_error_seconds"] == -1
    rerun = b["rerun"]
    assert rerun["critical_path_seconds_saved"] == 1
    assert rerun["elapsed_seconds_saved"] == 0
    assert rerun["recommendations"][1] == {
        "element": "compiler.bst",
        "action": "build",
        "job_seconds_saved": 6,
        "prior_potential_seconds": 1,
        "isolated_path_seconds_saved": 1,
    }
    assert main(args) == 0
    text = capsys.readouterr().out
    assert "Saved vs #1" in text and "Wall intervals unknown" in text
    assert main(args + ["--build-history", history(tmp_path, times.items()), "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["runs"][0]["predicted"]["seconds"] == 13


def test_wallclock_midnight_wait_and_pull_pruning(tmp_path):
    # A pulled compiler prunes its build-only bootstrap, but the app
    # still waits for the compiler's runtime library.
    events = [
        ("compiler.bst", 1, 5, "pull"),
        ("sub:lib.bst", 3, 7, "build"),
        ("app.bst", 9, 10, "build"),
    ]
    first = pair(tmp_path, 1, fixture(), timed(events, 12, 86396))
    run = analyze_runs([first], jobs=1)["runs"][0]
    assert run["observed"]["seconds"] == 5
    assert run["observed"]["ranking"] == [
        {"element": "app.bst", "action": "build", "seconds": 1, "potential_seconds": 1}
    ]
    assert run["pull_job_seconds"] == 4 and run["pulls"] == 1
    t = run["timeline"]
    assert t["peak_builders"] == 1
    assert t["unused_slot_seconds"] == 7
    assert t["at_capacity_seconds"] == t["builder_seconds"] == 5
    assert (t["pull_only_seconds"], t["build_only_seconds"], t["overlap_seconds"], t["unknown_seconds"]) == (
        2,
        3,
        2,
        5,
    )
    app = t["elements"]["app.bst"]
    assert app["dependency_ready_seconds"] == 7
    assert app["ready_wait_seconds"] == app["unknown_wait_seconds"] == 2
    assert app["at_capacity_seconds"] == 0
    assert t["elements"]["compiler.bst"]["at_capacity_seconds"] is None


def test_capacity_wait_is_bounded_and_never_assumed(tmp_path):
    g = fixture()
    g.cache_state["bootstrap.bst"] = "cached"
    text = timed([("compiler.bst", 1, 6, "build"), ("sub:lib.bst", 7, 9, "build"), ("app.bst", 9, 10, "build")], 11)
    first = pair(tmp_path, 1, g, text)
    for jobs, busy, unknown in ((1, 5, 2), (2, 0, 7), (None, None, 7)):
        lib = analyze_runs([first], jobs=jobs)["runs"][0]["timeline"]["elements"]["sub:lib.bst"]
        assert lib["at_capacity_seconds"] == busy and lib["unknown_wait_seconds"] == unknown
    bad = pair(tmp_path, 2, g, text.replace(stamp(9) + "[--", stamp(8) + "[--"))
    row = analyze_runs([bad])["runs"][0]
    assert row["timeline"] is None and "dependencies" in row["timeline_unavailable"]


def test_incomplete_duplicate_and_conflicting_jobs_never_train(tmp_path):
    g = fixture()
    g.nodes["app.bst"]["key"] = "deadbeef01"
    text = session(dict.fromkeys(g.nodes, 3))
    pairs = [
        pair(tmp_path, i, g, data)
        for i, data in enumerate(
            [
                text.replace(END, ""),
                text.replace("deadbeef", "abcdef01"),
                START + END,
                text.replace(END, event("app.bst", "00:00:02") + END),
                text,
            ]
        )
    ]
    report = analyze_runs(pairs)
    assert not report["complete"]
    for row in report["runs"][:-1]:
        assert row["issues"] and row["observed"] is None
    last = report["runs"][-1]
    assert last["observed"] and last["predicted"] is None and last["rerun"] is None
    assert main(["--run", *pairs[0], "--check"]) == 1


def test_input_validation_and_warm_build(tmp_path, capsys, monkeypatch):
    g = fixture()
    g.cache_state = dict.fromkeys(g.nodes, "cached")
    first = pair(tmp_path, 1, g, START + END)
    args = ["--run", *first]
    assert main(args + ["--check", "--format", "json"]) == 0
    warm = json.loads(capsys.readouterr().out)["runs"][0]
    assert warm["observed"]["seconds"] == 0 and not warm["observed"]["ranking"]
    for flags in [args, ["--actual", "other"], ["missing.bst"], ["-C", "."]]:
        assert main(args + flags) == 2
    g.metadata["options"] = {"arch": "x86"}
    mismatch = pair(tmp_path, 2, g, START + END)
    assert main(args + ["--run", *mismatch]) == 2
    g.cache_state = None
    cold = pair(tmp_path, 3, g, session(dict.fromkeys(g.nodes, 1)))
    assert main(["--run", *cold]) == 2
    monkeypatch.setattr(sys, "stdin", io.StringIO(session(dict.fromkeys(g.nodes, 1))))
    assert main(["--run", cold[0], "-", "--cold", "--check"]) == 0


def test_savings_match_independent_replays():
    rng = random.Random(331)
    for _ in range(140):
        tasks = {}
        durations = {}
        for i in range(rng.randrange(1, 30)):
            name = str(i)
            tasks[name, "artifact"] = [t for t in tasks if rng.random() < 0.13]
            tasks[name, "runtime"] = [(name, "artifact")]
            durations[name] = rng.randrange(0, 8)
        order = list(TopologicalSorter(tasks).static_order())

        def replay(skip=None):
            finish = {}
            for task in order:
                name, phase = task
                cost = durations[name] if name != skip and phase == "artifact" else 0
                finish[task] = cost + max((finish[t] for t in tasks[task]), default=0)
            return max(finish.values())

        result = critical_path(tasks, durations, savings=True)
        assert result["seconds"] == replay()
        ranking = {row["element"]: row["potential_seconds"] for row in result["ranking"]}
        for name in durations:
            assert ranking.get(name, 0) == result["seconds"] - replay(name)


def test_mixed_jobs_rerun_requires_same_dependencies(tmp_path):
    g = fixture()
    first = pair(tmp_path, 1, g, session(dict.fromkeys(g.nodes, 1)))
    g.edges["app.bst", "sub:lib.bst"] = frozenset(["build"])
    del g.edges["compiler.bst", "sub:lib.bst"]
    second = pair(tmp_path, 2, g, session(dict.fromkeys(g.nodes, 1)))
    report = analyze_runs([first, second])
    assert report["complete"]
    assert report["runs"][1]["rerun"] is None
    assert report["runs"][1]["predicted"] is not None


def test_wallclock_malformed_or_impossible_capacity(tmp_path):
    graph = fixture()
    graph.cache_state["bootstrap.bst"] = "cached"
    text = timed([("compiler.bst", 1, 7, "build"), ("sub:lib.bst", 2, 6, "build"), ("app.bst", 8, 10, "build")], 11)
    first = pair(tmp_path, 1, graph, text)
    row = analyze_runs([first], jobs=1)["runs"][0]
    assert row["timeline"] is None and "exceed" in row["timeline_unavailable"]
    second = pair(tmp_path, 2, graph, text.replace(stamp(2), "", 1))
    row = analyze_runs([second])["runs"][0]
    assert row["timeline"] is None and "timestamps" in row["timeline_unavailable"]
    assert row["observed"]["seconds"] == 8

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
import sys

import pytest
from .test_build_history import event
from .test_build_log import END, START
from .test_semantic import graph

from bst_tools.tree.cache_audit import audit, main, render
from bst_tools.tree.model import write_snapshot

APP = "app.bst"
TOOL = "tool.bst"
LIB = "sdk.bst:lib.bst"
A = "a" * 64
B = "b" * 64


def project():
    g = graph({(APP, TOOL): ["build"], (TOOL, LIB): ["run"]}, targets=[APP])
    for node in g.nodes.values():
        node["key"] = A
    g.cache_state = dict.fromkeys(g.nodes, "buildable")
    return g


def job(name=APP, key=A, elapsed="00:00:02", action="build", status="SUCCESS"):
    return event(name, elapsed, action, status).replace("deadbeef", key)


def pair(root, i, g, text, end=END):
    snapshot = root / f"2026-12-{i:02}.json"
    log = snapshot.with_suffix(".log")
    write_snapshot(g, snapshot)
    log.write_text(START + text + end)
    return snapshot, log


def test_repeats_are_per_element_and_key_with_mixed_evidence(tmp_path):
    g = project()
    runs = [
        pair(tmp_path, 1, g, job(key=A[:8]) + job(LIB)),
        pair(tmp_path, 2, g, job(elapsed="00:00:04.250000") + job(LIB, elapsed="00:00:00")),
        pair(tmp_path, 3, g, job(elapsed="00:00:11")),
    ]
    report = audit(runs, limit=1, explain=APP)
    summary = report["summary"]
    assert summary["builds"] == 5 and summary["repeats"] == 3
    assert summary["build_seconds"] == 19.25 and summary["repeat_seconds"] == 15.25
    assert summary["full_repeats"] == 2 and summary["full_repeat_seconds"] == 11
    assert summary["prefix_repeats"] == 1 and summary["prefix_repeat_seconds"] == 4.25
    assert summary["repeated_keys"] == 2 and len(report["ranking"]) == 1
    assert report["ranking"][0]["element"] == APP
    assert report["runs"][2]["jobs"][0]["prior_build_run"] == 2
    assert "repeated from run #2" in render(report)
    assert audit(runs, days=1)["summary"]["repeat_seconds"] == 11


def test_late_collision_and_unverifiable_jobs_do_not_establish_repeats(tmp_path):
    g = project()
    runs = [pair(tmp_path, 1, g, job(key=A[:8]) * 2 + job(TOOL, key="????????") + job(LIB, B) + job("outside.bst"))]
    g.nodes[APP]["key"] = A[:8] + B[8:]
    runs.append(pair(tmp_path, 2, g, job(key=g.nodes[APP]["key"])))
    summary = audit(runs)["summary"]
    assert summary["ambiguous"] == 2 and summary["missing"] == 2 and summary["mismatch"] == 1
    assert summary["repeats"] == 0 and summary["builds"] == 6


def test_remote_and_local_cache_evidence_are_separate(tmp_path):
    g = project()
    g.cache_state[TOOL] = "cached"
    cold = pair(tmp_path, 1, g, job(action="pull") + job(LIB, action="pull", status="SKIPPED") + job(LIB))
    g.cache_state[APP] = "cached"
    warm = pair(tmp_path, 2, g, "")
    conflicting = pair(tmp_path, 3, g, job())
    result = audit([cold, warm, conflicting], explain=APP)
    s = result["summary"]
    assert s["pulls"] == 1 and s["pull_seconds"] == 2
    assert s["local_availability"] == 3 / 5
    assert s["builds_after_skipped_pull"] == 1
    assert s["built_despite_cached"] == s["built_after_pull"] == 1
    assert s["repeats"] == 0
    assert result["runs"][2]["jobs"][0]["last_pull_run"] == 1
    assert not result["runs"][1]["jobs"]
    assert result["runs"][1]["explanation"]["prediction"] == "cached"
    assert result["issues"] == ["built_despite_cached"]


def test_key_change_causes_and_revert(tmp_path):
    g = project()
    g.details = {name: {k: {} for k in ("config", "vars", "env", "public")} for name in g.nodes}
    new = copy.deepcopy(g)
    for name in (APP, LIB):
        new.nodes[name]["key"] = B
    new.details[APP]["vars"]["CFLAGS"] = "-O3"
    runs = [pair(tmp_path, 1, g, job()), pair(tmp_path, 2, new, job(key=B)), pair(tmp_path, 3, g, job())]
    result = audit(runs, explain=APP)
    assert result["summary"]["builds_changed"] == 2
    assert result["summary"]["repeats"] == 1
    assert result["runs"][1]["explanation"]["changed_inputs"] == [LIB]
    assert result["runs"][1]["explanation"]["local"] == ["vars"]
    assert "changed_inputs" in render(result)
    del new.edges[TOOL, LIB]
    changed = audit([runs[0], pair(tmp_path, 4, new, job(key=B))], explain=APP)
    assert changed["runs"][1]["explanation"]["removed_inputs"] == [LIB]


def test_retry_failure_partial_session_and_legacy_snapshot(tmp_path):
    g = project()
    failed = pair(tmp_path, 1, g, job(status="FAIL"), end=END.replace("SUCCESS", "FAIL"))
    retry = pair(tmp_path, 2, g, job(action="pull", status="FAIL") + job(status="FAIL") + job(), end="")
    g.cache_state = None
    legacy = pair(tmp_path, 3, g, job() * 2)
    result = audit([failed, retry, legacy])
    s = result["summary"]
    assert s["builds"] == 3 and s["repeats"] == 2 and s["repeat_seconds"] == 4
    assert s["failed"] == 1 and s["incomplete_sessions"] == 2
    assert s["builds_after_failed_pull"] == 1 and s["cache_snapshots"] == 2
    assert audit([legacy])["summary"]["local_availability"] is None
    assert "incomplete_sessions" in result["issues"]


def test_command_json_text_stdin_and_invalid_pairs(tmp_path, capsys, monkeypatch):
    g = project()
    path, log = pair(tmp_path, 1, g, job())
    args = ["--run", str(path), str(log), "--deps", "none", "--check"]
    assert main(args) == 0
    assert "Successful builds" in capsys.readouterr().out
    monkeypatch.setattr(sys, "stdin", io.StringIO(log.read_text()))
    assert main(args + ["--run", str(path), "-", "--format", "json", "--all"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["ranking"][0]["count"] == 1
    for extra in (
        ["--run", str(path), str(log)],
        ["--explain", "bad.bst"],
        ["--run", "missing", str(log) + ".missing"],
    ):
        assert main(args + extra) == 2
        assert capsys.readouterr().out == ""
    g.metadata["options"] = {"arch": "arm"}
    bad = pair(tmp_path, 2, g, job())
    with pytest.raises(ValueError, match="options"):
        audit([(path, log), bad])
    with pytest.raises(ValueError, match="chronological"):
        audit([bad, (path, log)])
    g.metadata["strict"] = False
    with pytest.raises(ValueError, match="Strict"):
        audit([pair(tmp_path, 3, g, job())])


def test_same_key_lost_cache_state_and_non_build_records(tmp_path):
    g = project()
    g.cache_state[APP] = "cached"
    ready = pair(tmp_path, 1, g, "")
    g.cache_state[APP] = "buildable"
    after = pair(tmp_path, 2, g, job())
    result = audit([ready, after], deps="none", explain=APP)
    assert result["summary"]["no_longer_cached"] == 1
    assert result["summary"]["repeats"] == 0
    assert result["runs"][1]["jobs"][0]["previous_state"] == "cached"
    # First run needs only the cached target. The next one also needs the
    # compiler and its runtime library, even for --deps none.
    assert result["summary"]["planned_build"] == 3
    assert result["summary"]["local_availability"] == 1 / 4
    g.nodes[APP]["key"] = B
    assert audit([ready, pair(tmp_path, 3, g, job(key=B))])["summary"]["no_longer_cached"] == 0

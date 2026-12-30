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
"""Cross-command replay of the A30 scheduler matrix."""

import io
import json
import sys

import pytest

from bst_tools.tree.build_history_cli import main as history
from bst_tools.tree.build_log import read_log
from bst_tools.tree.cache_audit import main as cache
from bst_tools.tree.plan_cli import main as plan
from bst_tools.tree.review_analysis import ReviewSeries, compare_plans, plan_rows
from bst_tree import api

from .test_cache_audit import APP, A, B, job, pair
from .test_contracts import check
from .test_semantic import graph


def project(key=A):
    g = graph({}, targets=[APP])
    g.nodes[APP]["key"] = key
    g.cache_state = {APP: "buildable"}
    g.metadata.update(project="p", bst_version="2.8.2", options={}, plugins_sha256="e" * 64)
    return g


@pytest.mark.parametrize(
    "text,evidence,issues,samples",
    [
        (job(), ["full"], [], 1),
        (job(key=A[:8]), ["prefix"], [], 1),
        (job(key=B, action="pull") + job(), ["mismatch", "full"], ["mismatch", "multiple"], None),
        (job(key="????????"), ["missing"], ["missing"], None),
        (job(key=""), ["missing"], ["missing"], None),
        (job(key=B, action="pull", status="SKIPPED") + job(), ["full"], [], 1),
        (job(key=B, action="pull", status="FAIL") + job(key=B, status="FAIL") + job(), ["full"], [], 1),
        (job() * 2, ["full", "full"], ["multiple"], 2),
        (job(action="pull") + job(), ["full", "full"], ["multiple"], 1),
        (
            job(key=A[:8]) + job(key=A[:8] + B[8:]),
            ["ambiguous", "mismatch"],
            ["ambiguous", "mismatch", "multiple"],
            None,
        ),
    ],
)
def test_scheduler_matrix(tmp_path, capsys, text, evidence, issues, samples):
    g = project()
    snapshot, log = pair(tmp_path, 1, g, text)
    saved = tmp_path / "plan.json"
    saved.write_text(json.dumps(api.plan(g)))
    reports, actual = compare_plans((g, g), None, {}, read_log(log))
    assert plan_rows(reports, actual)[1] == ({APP} if issues else set())
    for source in (["--from-plan", str(saved)], ["--snapshot", str(snapshot)]):
        args = [*source, "--actual", str(log), "--check"]
        assert plan([*args, "--json"]) == int(bool(issues))
        report = json.loads(capsys.readouterr().out)
        check("bst-plan", report)
        assert report["actual"] == actual
    row = actual["elements"][APP]
    assert row["issues"] == issues
    assert [s["evidence"] for s in row["successes"]] == evidence
    assert actual["key_mismatch"] == ([APP] if "mismatch" in issues else [])
    assert plan(args) == int(bool(issues))
    output = capsys.readouterr().out
    if issues:
        assert "0 as planned" in output and all(label in output for label in evidence)

    runs = ["--run", str(snapshot), str(log), "--check", "--json"]
    for command, expected in ((plan, api.analyze_runs([(snapshot, log)])), (cache, api.audit([(snapshot, log)]))):
        assert command(runs) == int(bool(issues))
        result = json.loads(capsys.readouterr().out)
        assert result == expected
        check("bst-plan" if command is plan else "bst-cache-audit", result)
        run = result["runs"][0]
        assert [j["evidence"] for j in run["jobs"]] == evidence
    timing = api.analyze_runs([(snapshot, log)])["runs"][0]
    assert timing["builds"] + timing["pulls"] == len(evidence)
    assert not any("Missing successful job" in message for message in timing["issues"])
    assert history(["--snapshot", str(snapshot), str(log)]) == (2 if samples is None else 0)
    output = capsys.readouterr()
    if samples is None:
        assert not output.out and "key evidence" in output.err
    else:
        assert len(json.loads(output.out)["measurements"]) == samples


def test_late_collision_excludes_early_sample_and_rerun(tmp_path):
    other = A[:8] + B[8:]
    pairs = [
        pair(tmp_path, 1, project(), job(key=A[:8], elapsed="00:00:40")),
        pair(tmp_path, 2, project(), job()),
        pair(tmp_path, 3, project(other), job(key=other)),
    ]
    first, second, third = api.analyze_runs(pairs)["runs"]
    assert first["issues"] == [f"Ambiguous key prefix: {APP}"]
    assert first["observed"] is first["timeline"] is None
    assert second["predicted"] is second["rerun"] is None
    assert second["missing_history"] == [APP]
    assert third["predicted"]["seconds"] == 2 and third["rerun"]["previous_run"] == 2
    series = ReviewSeries(pairs, None, "run")
    old, new, log, _ = series.load(1, 1)
    reports, actual = compare_plans((old, new), None, {}, log)
    assert actual["elements"][APP]["issues"] == ["ambiguous"]
    assert not actual["consistent"] and plan_rows(reports, actual)[1] == {APP}


def test_pull_does_not_train_and_legacy_plan_matches_by_name(tmp_path, capsys):
    pull = pair(tmp_path, 1, project(), job(action="pull"))
    build = pair(tmp_path, 2, project(), job())
    first, second = api.analyze_runs([pull, build])["runs"]
    assert first["pulls"] == 1 and first["builds"] == 0
    assert second["predicted"] is None
    assert history(["--snapshot", *map(str, pull)]) == 0
    assert json.loads(capsys.readouterr().out)["measurements"] == []
    legacy = api.plan(project())
    del legacy["elements"][APP]["key"]
    saved = tmp_path / "legacy.json"
    saved.write_text(json.dumps(legacy))
    _, log = pair(tmp_path, 3, project(), job(key=""))
    assert plan(["--from-plan", str(saved), "--actual", str(log), "--check", "--json"]) == 0
    row = json.loads(capsys.readouterr().out)["actual"]["elements"][APP]
    assert row["successes"][0]["evidence"] == "name_only"


def test_reused_logs_and_distinct_copies(tmp_path, capsys, monkeypatch):
    snapshot, log = pair(tmp_path, 1, project(), job())
    alias = tmp_path / "alias"
    alias.hardlink_to(log)
    output = tmp_path / "history.json"
    output.write_text("unchanged")
    monkeypatch.setattr(sys, "stdin", io.StringIO(log.read_text()))
    for left, right in ((log, log), (log, alias), ("-", "-")):
        assert history([str(left), str(right), "-o", str(output)]) == 2
        assert "Duplicate input log" in capsys.readouterr().err
        assert output.read_text() == "unchanged"
        for analyze in (api.analyze_runs, api.audit):
            with pytest.raises(ValueError, match="Duplicate input log"):
                analyze([(snapshot, left), (snapshot, right)])
    with log.open() as stream:
        monkeypatch.setattr(sys, "stdin", stream)
        assert history(["-", str(log)]) == 2
        assert "Duplicate input log" in capsys.readouterr().err
    copy = tmp_path / "copy"
    copy.write_text(log.read_text())
    assert history([str(log), str(copy)]) == 0
    assert len(json.loads(capsys.readouterr().out)["measurements"]) == 2

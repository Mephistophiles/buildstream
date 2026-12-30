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
"""Saved inputs, policy checks and cross-command timing evidence."""

import json
import subprocess
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from bst_tools.tree import api
from bst_tools.tree.build_history_cli import main as collect
from bst_tools.tree.lint import main as lint
from bst_tools.tree.plan_cli import main as plan_cli

FIXTURES = Path(__file__).parent / "contracts"
LOG = str(FIXTURES / "build.log")


def snapshot(tmp_path, arch="x86_64"):
    graph = api.read_snapshot(FIXTURES / "after.json")
    graph.metadata.update(project="demo", bst_version="2.8.0", options={"arch": arch})
    path = tmp_path / (arch + ".json")
    api.write_snapshot(graph, path)
    return graph, str(path)


def saved():
    return api.plan(api.read_snapshot(FIXTURES / "after.json"), history=api.read_history(FIXTURES / "history.json"))


@pytest.mark.parametrize(
    "field",
    [
        "cache_source",
        "targets",
        "deps",
        "cold",
        "retry_failed",
        "complete",
        "elements",
        "build",
        "blocked",
        "unknown",
        "cached",
        "state",
        "via",
        "required_by",
        "action",
    ],
)
def test_missing_required_plan_fields(tmp_path, capsys, field):
    report = saved()
    del (report if field in report else report["elements"]["app.bst"])[field]
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(report))
    assert plan_cli(["--from-plan", str(path), "--actual", LOG, "--format", "json"]) == 2
    assert not capsys.readouterr().out


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d.update(targets=[]),
        lambda d: d.update(targets=["other.bst"]),
        lambda d: d.update(deps="invalid"),
        lambda d: d.update(cold=0),
        lambda d: d.update(cache_source="cold"),
        lambda d: d.update(estimate=None),
        lambda d: d["estimate"].update(covered=True),
        lambda d: d["estimate"]["compatibility"].update(status="matching"),
        lambda d: d["estimate"]["compatibility"]["fields"].update(options="invalid"),
        lambda d: d["estimate"].update(known_seconds=-1),
        lambda d: d["estimate"]["elements"]["lib.bst"].update(samples=0),
        lambda d: d["elements"]["app.bst"].update(state=[]),
        lambda d: d.update(extra=float("nan")),
    ],
)
def test_malformed_plan(tmp_path, capsys, mutate):
    report = saved()
    mutate(report)
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(report))
    assert plan_cli(["--from-plan", str(path), "--actual", LOG, "--check", "--format", "json"]) == 2
    assert not capsys.readouterr().out


def test_installed_plan_replay(tmp_path):
    path = tmp_path / "plan.json"
    command = ["bst-plan", "--from-plan", str(path), "--actual", LOG, "--check", "--format", "json"]

    def replay(report, status):
        path.write_text(json.dumps(report))
        result = subprocess.run(command, capture_output=True, timeout=30, check=False)
        assert result.returncode == status, result.stderr
        if status == 2:
            assert not result.stdout
            return
        data = json.loads(result.stdout)
        Draft202012Validator(api.report_schema("bst-plan")).validate(data)
        return data

    report = saved()
    report["future"] = [42]
    row = report["elements"]["app.bst"]
    row["key"] = "f" * 64
    assert replay(report, 1)["actual"]["key_mismatch"] == ["app.bst"]
    del report["estimate"]["compatibility"]  # Saved before timing context was recorded.
    del row["key"]
    result = replay(report, 0)
    assert result["elements"]["app.bst"]["key"] is None and result["future"] == [42]
    report["build"].remove("app.bst")
    report["blocked"].append("app.bst")
    report.update(complete=False)
    row["action"] = "blocked"
    assert not replay(report, 1)["actual"]["consistent"]
    del report["targets"]
    replay(report, 2)


def test_lint_context(tmp_path, capsys):
    old, first = snapshot(tmp_path)
    new, second = snapshot(tmp_path, "aarch64")
    args = ["--baseline", first, "--snapshot", second, "--format", "json"]
    assert lint(args) == 0
    data = json.loads(capsys.readouterr().out)
    Draft202012Validator(api.report_schema("bst-lint")).validate(data)
    assert data["baseline"]["context"]["options"] == "conflicting"
    assert lint([*args, "--strict-context", "--fail-on", "never"]) == 2
    result = capsys.readouterr()
    assert not result.out and "options" in result.err
    new.metadata = old.metadata.copy()
    assert not api.lint(new, api.policy(), baseline=old, strict_context=True)["failed"]
    for field in ("project", "bst_version", "options", "strict"):
        new.metadata = old.metadata.copy()
        del new.metadata[field]
        with pytest.raises(ValueError, match=field + " unknown"):
            api.lint(new, api.policy(), baseline=old, strict_context=True)
    with pytest.raises(ValueError, match="baseline"):
        api.lint(old, api.policy(), strict_context=True)


def test_scoped_history_pipeline(tmp_path):
    graph, path = snapshot(tmp_path)
    other, arm = snapshot(tmp_path, "aarch64")
    output = str(tmp_path / "history.json")
    subprocess.run(["bst-build-history", "--snapshot", path, LOG, "-o", output], check=True, timeout=30)
    data = json.loads(Path(output).read_text())
    Draft202012Validator(api.report_schema("bst-build-history", 2)).validate(data)
    assert data["context"] == graph.metadata
    args = [LOG, "--merge", output, "-o", output]
    assert collect([*args, "--snapshot", path]) == 0
    original = Path(output).read_bytes()
    assert collect([*args, "--snapshot", arm]) == 2
    assert collect(args) == 2
    assert Path(output).read_bytes() == original
    rows = api.read_history(output)
    assert api.plan(graph, history=rows)["estimate"]["serial_seconds"] == 5
    assert api.estimate(["app.bst"], rows)["elements"]["app.bst"]["samples"] == 2
    for use in (
        lambda: api.plan(other, history=rows),
        lambda: api.optimize(other, history=rows),
        lambda: api.lint(other, api.policy(), baseline=other, history=rows),
        lambda: api.estimate(["lib.bst"], rows + [{"element": "lib.bst", "seconds": 9}]),
        lambda: api.lint(
            graph,
            api.policy(),
            baseline=graph,
            history=api.read_history(FIXTURES / "history.json"),
            strict_context=True,
        ),
    ):
        with pytest.raises(ValueError, match="context|history"):
            use()
    graph.nodes["app.bst"]["key"] = "e" * 64
    api.write_snapshot(graph, path)
    assert collect([*args, "--snapshot", path]) == 2
    assert Path(output).read_bytes() == original


def test_size_measurements_need_full_keys_in_strict_mode(tmp_path):
    graph, _ = snapshot(tmp_path)
    rules = [{"id": "size", "type": "size-growth", "max-increase": 0, "severity": "error"}]

    def compare(strict):
        size = {name: (node["kind"], node["key"], 5) for name, node in graph.nodes.items()}
        return api.lint(graph, rules, baseline=graph, sizes=(size, size), strict_context=strict)

    assert not compare(True)["failed"]
    for key in (None, "aa"):
        graph.nodes["app.bst"]["key"] = key
        assert not compare(False)["failed"]
        with pytest.raises(ValueError, match="full key"):
            compare(True)


def plugin_snapshot(tmp_path, index, digest):
    graph = api.read_snapshot(FIXTURES / "usage-graph.json")
    if digest is None:
        del graph.metadata["plugins_sha256"]
    else:
        graph.metadata["plugins_sha256"] = digest
    path = tmp_path / f"snapshot-{index}.json"
    api.write_snapshot(graph, path)
    return graph, str(path)


def test_plugin_history_forecast_and_merge(tmp_path, capsys):
    from bst_tools.tree.review_analysis import compare_plans

    graph, first = plugin_snapshot(tmp_path, 1, "a" * 64)
    external, unknown = plugin_snapshot(tmp_path, 2, None)
    other, last = plugin_snapshot(tmp_path, 3, "b" * 64)
    path = tmp_path / "history.json"
    assert collect(["--snapshot", first, LOG, "-o", str(path)]) == 0
    data = json.loads(path.read_text())
    Draft202012Validator(api.report_schema("bst-build-history", 2)).validate(data)
    assert data["context"] == graph.metadata
    rows = api.read_history(path)
    timing = api.plan(graph, history=rows)["estimate"]
    assert timing["compatibility"]["status"] == "matching" and timing["serial_seconds"] == 5
    timing = api.plan(external, history=rows)["estimate"]
    assert timing["compatibility"]["status"] == "unknown" and timing["serial_seconds"] == 5
    args = ["--snapshot", last, "--build-history", str(path), "-j", "2"]
    report = api.plan(other, history=rows, jobs=2)
    assert plan_cli([*args, "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == report
    Draft202012Validator(api.report_schema("bst-plan")).validate(report)
    timing = report["estimate"]
    assert report["complete"] and timing["covered"] == 3 and timing["known_seconds"] == 5
    assert timing["compatibility"]["fields"]["plugins_sha256"] == "conflicting"
    assert timing["serial_seconds"] is timing["critical_path_seconds"] is timing["scheduled_seconds"] is None
    assert plan_cli(args) == 0
    assert "plugins_sha256 conflicting" in capsys.readouterr().out
    costs = api.optimize(other, history=rows, remove=["tool.bst"], jobs=2)
    assert costs["compatibility"]["status"] == "conflicting"
    assert costs["summary"]["covered"] == 0
    assert costs["scenario"]["scheduled_saved_seconds"] is None
    assert costs["scenario"]["avoided"]["serial_seconds"] is None
    with pytest.raises(ValueError, match="plugins_sha256"):
        api.lint(other, api.policy(), baseline=graph, history=rows)
    with pytest.raises(ValueError, match="plugins_sha256"):
        api.lint(external, api.policy(), baseline=graph, strict_context=True)
    reports, _ = compare_plans((graph, other), None, {"history": rows}, None)
    assert all(r["estimate"]["serial_seconds"] is None for r in reports)
    merge = [LOG, "--merge", str(path), "-o", str(path), "--snapshot"]
    assert collect([*merge, first]) == 0
    original = path.read_bytes()
    for snapshot_path in (unknown, last):
        assert collect([*merge, snapshot_path]) == 2
        assert path.read_bytes() == original
    old = [dict(row, context=external.metadata) for row in rows]
    changed = [dict(row, context=other.metadata) for row in rows]
    for mixed in (rows + changed, old + rows, rows + old + changed):
        with pytest.raises(ValueError, match="plugins_sha256"):
            api.estimate(["app.bst"], mixed)
    data["context"]["plugins_sha256"] = "invalid"
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="plugins_sha256"):
        api.read_history(path)


def test_series_preserves_measurements_across_inventory_gap(tmp_path):
    pairs = []
    for i, digest in enumerate(("a" * 64, None, "b" * 64, "b" * 64)):
        _, path = plugin_snapshot(tmp_path, i, digest)
        log = tmp_path / f"run-{i}.log"
        text = Path(LOG).read_text()
        log.write_text(text.replace("00:00:03", "00:00:09") if i == 2 else text)
        pairs.append((path, str(log)))
    timing = api.analyze_runs(pairs)
    cache = api.audit(pairs)
    for command, report in (("bst-plan", timing), ("bst-cache-audit", cache)):
        Draft202012Validator(api.report_schema(command)).validate(report)
        assert report["compatibility"]["status"] == "conflicting"
        assert report["runs"][1]["compatibility"]["status"] == "unknown"
        assert "plugins_sha256" not in report["runs"][1]["context"]
        assert report["runs"][2]["context"]["plugins_sha256"] == "b" * 64
    assert cache["summary"]["builds_unchanged"] == 9
    assert cache["summary"]["builds_changed"] == 0
    _, gap, changed, repeat = timing["runs"]
    assert gap["predicted"]["seconds"] == 5
    assert changed["observed"]["seconds"] == 11
    assert changed["predicted"] is changed["rerun"] is changed["prediction_error_seconds"] is None
    assert repeat["predicted"]["seconds"] == 11
    assert repeat["compatibility"]["status"] == "matching"
    for command, expected in (("bst-plan", timing), ("bst-cache-audit", cache)):
        argv = [command, "--json"]
        for path, log in pairs:
            argv.extend(["--run", path, log])
        assert json.loads(subprocess.check_output(argv, timeout=30)) == expected
    paths = [path for path, _ in pairs]
    output = tmp_path / "seed.json"
    assert collect(["--snapshot", paths[0], LOG, "-o", str(output)]) == 0
    rows = api.read_history(output)
    seeded = api.analyze_runs(pairs[2:], history=rows)
    assert seeded["compatibility"]["status"] == "conflicting"
    assert seeded["runs"][0]["predicted"] is None
    assert seeded["runs"][1]["predicted"]["seconds"] == 11
    graph = api.read_snapshot(paths[1])
    graph.nodes["app.bst"]["key"] = "f" * 64
    api.write_snapshot(graph, paths[1])
    trends = api.trends(paths, history=rows, explain="app.bst")
    Draft202012Validator(api.report_schema("bst-optimize")).validate(trends)
    assert trends["compatibility"]["status"] == "conflicting"
    assert trends["summary"]["count"] == 2 and trends["summary"]["serial_seconds"] is None
    assert trends["intervals"][0]["explanation"]["serial_seconds"] is None

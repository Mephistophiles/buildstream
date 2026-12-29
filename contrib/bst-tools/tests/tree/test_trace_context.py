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
"""One negative-evidence decision across replay, advisory edits and baseline CI."""

import io
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from bst_tools.tree import lint, live_context, trace_context, usage_cli
from bst_tools.tree.impact_cli import main as impact
from bst_tools.tree.model import read_snapshot, write_snapshot
from bst_tools.tree.optimization import optimize
from bst_tools.tree.optimize import main as optimize_cli
from bst_tools.tree.trace import encode, replay
from bst_tools.tree.usage import analyze
from bst_tools.tree.usage_review import impact_report

from .test_contracts import check
from .test_lint_usage import CONFIG, RULES

DATA = Path(__file__).parent / "contracts"
SNAPSHOT = DATA / "usage-graph.json"
TOOL = DATA / "usage-tool.jsonl"
LEGACY = DATA / "tool-only.jsonl"


def stream(path=TOOL, **changes):
    header, rest = path.read_bytes().split(b"\n", 1)
    return io.BytesIO(encode({**json.loads(header), **changes}) + rest)


def test_a15_version_conflict_still_replays_but_proposes_no_edits(tmp_path, capsys):
    graph = read_snapshot(DATA / "after.json")
    graph.metadata.update(project="probe", options={}, bst_version="2.8.2")
    path = tmp_path / "snapshot.json"
    write_snapshot(graph, path)
    assert replay(stream(LEGACY), graph=graph)["attempts"][0]["inputs"][0]["provider"] == "tool.bst"
    args = ["--snapshot", str(path)]
    assert usage_cli.main([str(LEGACY), *args, "--hints", "always", "--json"]) == 0
    captured = capsys.readouterr()
    assert "bst-impact" not in captured.err
    report = json.loads(captured.out)
    check("bst-usage", report)
    assert report["compatibility"]["status"] == "conflicting"
    rows = {r["provider"]: r for r in report["attempts"][0]["dependencies"]}
    assert rows["tool.bst"]["status"] == "observed" and rows["tool.bst"]["inputs"]
    assert rows["lib.bst"]["status"] == "unknown" and "bst-version-mismatch" in rows["lib.bst"]["reasons"]
    assert usage_cli.main([str(LEGACY), *args, "--only-unobserved"]) == 0
    text = capsys.readouterr().out
    assert "bst-version-mismatch" in text and "No matching dependencies" in text

    for command in (impact, optimize_cli):
        flags = [*args, "--suggest-build", "app.bst", "--trace", str(LEGACY)]
        assert command(flags) == 0 and "bst-version-mismatch" in capsys.readouterr().out
        assert command([*flags, "--json"]) == 0
        result = json.loads(capsys.readouterr().out)
        review = result["usage"]
        assert review["eligible"] == review["edits"] == []
        assert review["attempts"][0]["compatibility"] == report["compatibility"]
        assert "scenario" not in result
    for extra in ([], ["--baseline", str(path), "--baseline-trace", str(LEGACY)]):
        assert lint.main([*args, "--trace", str(LEGACY), "--config", CONFIG, *extra]) == 2
        assert "bst-version-mismatch" in capsys.readouterr().err


@pytest.mark.parametrize("field", ["project", "options", "plugins"])
def test_conflicting_context_vetoes_matching_run_in_either_order(field):
    graph = read_snapshot(SNAPSHOT)
    context = replay(stream())["context"]
    context[field + "_sha256"] = "0" * 64
    reason = field + "-mismatch"
    bad = {"context": context, "run_id": "conflict"}
    for rows in ([{}, bad], [bad, {}]):
        review = impact_report(graph, "app.bst", [stream(**row) for row in rows])["usage"]
        assert not review["eligible"] and not review["edits"]
        assert any(reason in row["compatibility"]["reasons"] for row in review["attempts"])
        result = optimize(graph, suggest_build="app.bst", traces=[stream(**row) for row in rows])
        assert result["usage"] == review and not result["suggestions"]["edits"]
    with pytest.raises(ValueError, match=reason):
        lint.check(graph, RULES, traces=[stream(), stream(**bad)])
    with pytest.raises(ValueError, match=reason):
        lint.check(graph, RULES, baseline=graph, baseline_traces=[stream(**bad)], traces=[stream()])


def test_legacy_or_incomplete_context_is_unknown_without_false_fixes():
    graph = read_snapshot(SNAPSHOT)
    context = replay(stream())["context"]
    for path, updates, reason in [
        (LEGACY, {}, "missing-project"),
        (TOOL, {"context": {"format_version": 1}}, "missing-options"),
        (TOOL, {"context": dict(context, plugins_sha256=None)}, "missing-plugins"),
    ]:
        def incomplete(path=path, updates=updates):
            return stream(path, run_id="partial", **updates)

        usage = analyze(incomplete(), graph=graph)
        assert usage["compatibility"]["status"] == "unknown"
        assert reason in usage["compatibility"]["reasons"]
        assert not impact_report(graph, "app.bst", [stream(), incomplete()])["usage"]["eligible"]
        single = lint.check(graph, RULES, traces=[incomplete()])
        assert not single["findings"] and "current-" + reason in single["usage"][0]["skipped"]
        for before, after in ((stream(), incomplete()), (incomplete(), stream())):
            result = lint.check(graph, RULES, baseline=graph, baseline_traces=[before], traces=[after])
            assert not result["findings"] and not result["baseline"]["resolved"]
            assert result["usage"][0]["skipped"]


def test_snapshot_context_cannot_be_filled_from_a_journal():
    for key, reason in [
        ("bst_version", "missing-bst-version"),
        ("plugins_sha256", "missing-plugins"),
        ("options", "missing-options"),
        ("project", "missing-project"),
    ]:
        graph = read_snapshot(SNAPSHOT)
        del graph.metadata[key]
        decision = analyze(stream(), graph=graph)["compatibility"]
        assert decision == {"status": "unknown", "reasons": [reason]}
        assert not optimize(graph, suggest_build="app.bst", traces=[stream()])["usage"]["eligible"]


def test_plugin_drift_between_otherwise_matching_revisions():
    graph, base = read_snapshot(SNAPSHOT), read_snapshot(SNAPSHOT)
    base.metadata["plugins_sha256"] = "d" * 64
    old = dict(replay(stream())["context"], plugins_sha256="d" * 64)
    with pytest.raises(ValueError, match="plugins-mismatch"):
        lint.check(graph, RULES, baseline=base, traces=[stream()], baseline_traces=[stream(context=old)])


@pytest.mark.parametrize("invalid", [
    None, [], {}, {"format_version": True}, {"format_version": 2},
    {"format_version": 1, "options_sha256": "bad"},
    {"format_version": 1, "plugins_sha256": []},
    {"format_version": 1, "env": "SECRET"},
])
def test_invalid_extension_does_not_downgrade_to_legacy(invalid):
    with pytest.raises(ValueError, match="trace context"):
        replay(stream(context=invalid))


def test_plugin_identity_uses_sorted_distribution_metadata_without_loading_plugins(monkeypatch, tmp_path):
    ep = SimpleNamespace(group="buildstream.plugins.sources", name="git", value="demo:git")
    one = SimpleNamespace(metadata={"Name": "Plugin_A"}, version="1", entry_points=[ep])
    two = SimpleNamespace(metadata={"Name": "plugin-b"}, version="2", entry_points=[ep])
    unrelated = SimpleNamespace(entry_points=[SimpleNamespace(group="console_scripts")])
    installed = [one, two]
    monkeypatch.setattr(live_context, "distributions", lambda: installed)
    digest = live_context.plugin_digest()
    assert digest and live_context.plugin_digest(tmp_path / "elsewhere") is None
    installed[:] = [unrelated, two, one]
    one.metadata["Name"] = "plugin-a"
    assert live_context.plugin_digest() == digest
    two.version = "3"
    assert live_context.plugin_digest() != digest
    a = trace_context.context("demo", {"x": "1", "y": "2"}, digest)
    assert a == trace_context.context("demo", {"y": "2", "x": "1"}, digest)
    assert trace_context.context("demo", {}, digest)["options_sha256"] is not None

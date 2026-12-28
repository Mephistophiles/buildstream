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
"""Trace evidence in single-graph and baseline CI policy checks."""

import copy
import io
import json
import sys
from pathlib import Path

import pytest
from .test_lint_baseline import config
from .test_usage import ACTION, END, EXEC, FINISH, HEADER, LIB, OPEN, START, STATS, TOOL

from bst_tools.tree.lint import check, main, policy, render
from bst_tools.tree.model import read_snapshot
from bst_tools.tree.trace import encode

DATA = Path(__file__).parent / "contracts"
SNAPSHOT = str(DATA / "usage-graph.json")
CONFIG = str(DATA.parents[2] / "examples/lint-usage.yml")
RULES = policy(CONFIG)
OBSERVED = [START, LIB, TOOL, ACTION, EXEC, OPEN, FINISH]
UNOBSERVED = [START, LIB, TOOL, ACTION, EXEC, FINISH]


def stream(events, run="example", *, header=HEADER, stats=STATS, end=END):
    return io.BytesIO(b"".join(map(encode, [dict(header, run_id=run), *events, stats, end])))


def compare(old, new, **options):
    graph = read_snapshot(SNAPSHOT)
    return check(graph, RULES, baseline=graph, baseline_traces=[old], traces=[new], **options)


def test_same_graph_usage_change_is_advisory_even_at_warning_threshold():
    result = compare(stream(OBSERVED), stream(UNOBSERVED), fail_on="warning")
    assert result["baseline"]["new"] == 1
    assert result["summary"] == {"warning": 1, "error": 0} and not result["failed"]
    (item,) = result["findings"]
    assert item["advisory"] and item["changed_edge"] is None
    assert item["path"] == ["app.bst", "lib.bst"] and item["types"] == ["build", "run"]
    assert "retain runtime role" in render(result)
    same = compare(stream(UNOBSERVED), stream(UNOBSERVED))
    assert not same["findings"] and same["baseline"]["existing"][0]["to"] == "lib.bst"
    fixed = compare(stream(UNOBSERVED), stream(OBSERVED))
    assert not fixed["findings"] and fixed["baseline"]["resolved"][0]["to"] == "lib.bst"


def test_new_edge_key_and_yaml_origin_and_removed_role():
    new = read_snapshot(SNAPSHOT)
    old = copy.deepcopy(new)
    old.edges["app.bst", "lib.bst"] = frozenset(["run"])
    del old.edges["tool.bst", "lib.bst"]
    old.nodes["app.bst"]["key"] = "d" * 64
    origin = {"file": "app.bst", "line": 7, "column": 2}
    new.provenance = {"app.bst": {"dependency_origins": {"lib.bst": origin}}}
    events = [dict(START, key="d" * 64), TOOL, ACTION, EXEC, FINISH]
    result = check(new, RULES, baseline=old, traces=[stream(UNOBSERVED)], baseline_traces=[stream(events)])
    (finding,) = result["findings"]
    assert finding["changed_edge"]["previous_types"] == ["run"]
    assert finding["origin"] == origin
    reverse = check(old, RULES, baseline=new, traces=[stream(events)], baseline_traces=[stream(UNOBSERVED)])
    assert reverse["baseline"]["resolved"][0]["to"] == "lib.bst"


def test_nested_consumers_have_independent_identity_and_filters(tmp_path):
    g = read_snapshot(SNAPSHOT)
    g.nodes["image.bst"] = g.nodes["other.bst"] = dict(g.nodes["app.bst"])
    g.targets = ["image.bst"]
    g.edges["image.bst", "app.bst"] = g.edges["image.bst", "other.bst"] = frozenset(["run"])
    for dep in ("tool.bst", "lib.bst"):
        g.edges["other.bst", dep] = g.edges["app.bst", dep]

    def other(events):
        return [dict(e, attempt=2, element="other.bst") for e in events]

    rules = policy(config(tmp_path, [dict(RULES[0], targets=["image*"], match=["lib*"], exclude=["skip*"])]))
    result = check(
        g,
        rules,
        baseline=g,
        baseline_traces=[stream(UNOBSERVED + other(OBSERVED))],
        traces=[stream(OBSERVED + other(UNOBSERVED))],
    )
    assert result["findings"][0]["access_path"] == ["image.bst", "other.bst"]
    assert result["baseline"]["resolved"][0]["from"] == "app.bst"
    rules[0]["exclude"] = ["lib.bst"]
    assert not check(g, rules, traces=[stream(UNOBSERVED)])["findings"]


@pytest.mark.parametrize(
    "bad",
    [
        lambda: stream([]),
        lambda: stream([dict(START, status="cached")]),
        lambda: stream([dict(START, status="pulled")]),
        lambda: stream([START, LIB, TOOL, dict(ACTION, mode="hooks"), FINISH]),
        lambda: stream([START, LIB, TOOL, dict(ACTION, mode="remote"), FINISH]),
        lambda: stream(OBSERVED, stats=dict(STATS, dropped=1)),
        lambda: stream(OBSERVED, end=dict(END, exit_code=130)),
        lambda: stream([*OBSERVED[:-1], dict(FINISH, status="failed")]),
        lambda: stream([*OBSERVED[:-1], dict(ACTION, action=2), FINISH]),
        lambda: stream(OBSERVED, header=dict(HEADER, targets=["other.bst"])),
        lambda: stream(
            [*OBSERVED[:-1], {"kind": "gap", "attempt": 1, "reason": "unresolved-syscalls", "count": 1}, FINISH]
        ),
    ],
)
def test_gaps_never_introduce_or_resolve_findings(bad):
    for old, new in ((bad(), stream(UNOBSERVED)), (stream(UNOBSERVED), bad())):
        report = compare(old, new)
        assert not report["findings"] and not report["baseline"]["resolved"]
        assert report["usage"][0]["skipped"] and "Skipped app.bst" in render(report)


def test_missing_stage_or_ambiguous_owner_is_not_a_fix():
    for stage in (dict(LIB, paths=[]), dict(LIB, paths=TOOL["paths"] + LIB["paths"])):
        events = [
            START,
            stage,
            dict(TOOL, paths=TOOL["paths"] + ["/bin/other"]),
            ACTION,
            dict(EXEC, path="/bin/other"),
            FINISH,
        ]
        result = compare(stream(UNOBSERVED), stream(events))
        assert not result["baseline"]["resolved"]
        assert "lib.bst" in result["usage"][0]["unknown_providers"]


def test_repeated_journals_and_retries_and_independent_structural_checks():
    g = read_snapshot(SNAPSHOT)
    runs = [stream(UNOBSERVED), stream(OBSERVED, "two")]
    assert not check(g, RULES, traces=runs)["findings"]
    events = UNOBSERVED + [dict(row, attempt=2) for row in OBSERVED]
    assert not check(g, RULES, traces=[stream(events)])["findings"]
    result = check(g, policy() + RULES, traces=[stream(UNOBSERVED)], fail_on="warning")
    assert result["failed"] and result["summary"]["warning"] == 2
    with pytest.raises(ValueError, match="Duplicate trace"):
        check(g, RULES, traces=[stream(UNOBSERVED), stream(UNOBSERVED)])


def test_different_architectures_or_mismatched_artifacts_fail_validation():
    base = read_snapshot(SNAPSHOT)
    for field, value in (("options", {"arch": "arm64"}), ("project", None), ("bst_version", "2.7")):
        current = copy.deepcopy(base)
        current.metadata[field] = value
        with pytest.raises(ValueError, match="context"):
            check(current, RULES, baseline=base, baseline_traces=[stream(OBSERVED)], traces=[stream(UNOBSERVED)])
    with pytest.raises(ValueError, match="version"):
        compare(stream(OBSERVED), stream(UNOBSERVED, header=dict(HEADER, bst_version="2.7")))
    with pytest.raises(ValueError, match="mismatched key"):
        compare(stream(OBSERVED), stream([START, dict(LIB, artifact=TOOL["artifact"]), *UNOBSERVED[2:]]))


def test_cli_default_policy_stdin_and_errors(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(stream(UNOBSERVED)))
    args = ["--snapshot", SNAPSHOT, "--trace", "-"]
    assert main(args + ["--format", "json"]) == 0
    assert "unused-build" in json.loads(capsys.readouterr().out)["applied"]
    bad = config(tmp_path, [dict(RULES[0], severity="error")])
    for options in (
        args + ["--config", str(bad)],
        args + ["--baseline", SNAPSHOT],
        args + ["--baseline-trace", "-"],
        ["--snapshot", SNAPSHOT, "--config", CONFIG],
        ["--trace", "-", "app.bst"],
        ["--snapshot", SNAPSHOT, "--baseline-trace", "-"],
    ):
        assert main(options) == 2
        output = capsys.readouterr()
        assert output.err and not output.out


def test_probe_integration_and_file_reads_protect_a_provider():
    from bst_tools.tree.usage import analyze

    header = dict(HEADER, observer="file-access")
    for event, reason in [
        (dict(OPEN, operation="newfstatat"), "metadata-probe"),
        ({"kind": "request", "attempt": 1, "executable": "sh", "integration": "lib.bst"}, "integration-command"),
        (dict(OPEN, operation="read"), None),
    ]:
        events = [*UNOBSERVED[:-1], event, FINISH]
        result = analyze(stream(events, header=header), graph=read_snapshot(SNAPSHOT))
        row = result["attempts"][0]["dependencies"][0]
        if reason:
            assert row["status"] == "unknown" and reason in row["reasons"]
        else:
            assert row["status"] == "observed" and row["file_events"][0]["operation"] == "read"
        assert not compare(stream(OBSERVED, header=header), stream(events, header=header))["findings"]
    mixed = compare(stream(OBSERVED), stream(UNOBSERVED, header=header))
    assert mixed["usage"][0]["skipped"] == ["coverage-changed"]
    with pytest.raises(ValueError, match="file-access"):
        analyze(stream(events))

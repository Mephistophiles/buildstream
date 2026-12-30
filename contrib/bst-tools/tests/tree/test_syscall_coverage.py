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
"""Cross-command coverage decisions, including old and interrupted journals."""

import io

import pytest

from bst_tools.tree import lint, usage, usage_options
from bst_tools.tree.optimization import optimize
from bst_tools.tree.trace import encode, replay
from bst_tools.tree.trace_backend import classify
from bst_tools.tree.usage_review import impact_report

from .test_contracts import check
from .test_lint_usage import RULES
from .test_trace import call
from .test_usage import ACTION, END, EXEC, FINISH, HEADER, LIB, OPEN, START, STATS, TOOL, providers, snapshot

HEADER_V1 = dict(HEADER, observer="file-access", syscall_coverage_version=1)
SUMMARY = dict(kind="syscall-summary", attempt=1, action=1, counts={})
AGGREGATE = dict(kind="gap", attempt=1, reason="unresolved-syscalls", count=50000)
READ = dict(EXEC, operation="read")
BASE = [START, LIB, TOOL, ACTION, READ]


def journal(*records, header=HEADER_V1, footer=(FINISH, STATS, END)):
    return io.BytesIO(b"".join(map(encode, [header, *BASE, *records, *footer])))


@pytest.mark.parametrize(
    "line,reason",
    [
        (call("relative.h"), "relative-path"),
        (call("/usr/../header"), "invalid-path"),
        (rb'openat(AT_FDCWD, "\xff", 0) = 4', "undecodable-path"),
        (rb'openat(AT_FDCWD, "\x2f"..., 0) = 4', "truncated-record"),
        (b'12 read(7, ""..., 512) = 4', "missing-descriptor"),
        (b'12 read(7, "", 512) = 0', "zero-byte-read"),
        (b'pread64(7</usr/lib>, "", 5, 0) = 0', "zero-byte-read"),
        (b'read(3<pipe:[10]>, ""..., 5) = 2', "non-file-descriptor"),
        (b"[pid 12] openat(AT_FDCWD, <unfinished ...>", "split-call"),
        (b"12 <... openat resumed>) = 3", "split-call"),
        (b'openat(AT_FDCWD, "x", 0) = -1 ENOENT', "failed-call"),
        (b'openat(AT_FDCWD, "x", 0) = ?', "unparsed-call"),
        (b"--- SIGCHLD ---", "non-event"),
    ],
)
def test_classification(line, reason):
    assert classify(line) == reason


@pytest.mark.parametrize(
    "reason,blocked",
    [
        ("zero-byte-read", False),
        ("non-event", False),
        ("failed-call", False),
        ("relative-path", True),
        ("undecodable-path", True),
        ("truncated-record", True),
        ("missing-descriptor", True),
        ("unparsed-call", True),
        ("split-call", True),
        ("legacy", True),
    ],
)
def test_equal_counts_across_consumers(reason, blocked):
    graph = snapshot()

    def stream():
        if reason == "legacy":
            return journal(AGGREGATE, header=dict(HEADER, observer="file-access"))
        return journal(dict(SUMMARY, counts={reason: 50000}))

    result = usage.analyze(stream(), graph=graph)
    check("bst-usage", result)
    item = result["attempts"][0]
    assert item["unresolved"] == (50000 if blocked else 0)
    assert item["coverage"] == "partial" and bool(item["gaps"]) == blocked
    assert providers(result)["lib.bst"]["status"] == ("unknown" if blocked else "unobserved")
    assert reason in usage.render(result)
    for filters in ({}, {"consumer": "app.bst"}, {"provider": "tool.bst"}, {"filename": READ["path"]}):
        row = providers(usage.analyze(stream(), graph=graph, **filters))["tool.bst"]
        assert row["status"] == "observed" and row["file_events"][0]["operation"] == "read"
    filtered = usage.analyze(stream(), graph=graph, only_unobserved=True)
    assert bool(providers(filtered)) != blocked
    impact = impact_report(graph, "app.bst", [stream()])
    optimized = optimize(graph, suggest_build="app.bst", traces=[stream()])
    check("bst-impact", impact)
    check("bst-optimize", optimized)
    review = impact["usage"]
    assert review == optimized["usage"] and any(reason in line for line in usage_options.render(review))
    assert review["eligible"] == ([] if blocked else ["lib.bst"])
    assert ("scenario" in optimized) != blocked
    single = lint.check(graph, RULES, traces=[stream()])
    assert bool(single["findings"]) != blocked
    assert not single["failed"]
    for old, new in ((stream(), journal(OPEN, SUMMARY)), (journal(OPEN, SUMMARY), stream())):
        result = lint.check(graph, RULES, baseline=graph, baseline_traces=[old], traces=[new])
        check("bst-lint", result)
        assert bool(result["usage"][0]["skipped"]) == blocked
        assert bool(result["findings"] or result["baseline"]["resolved"]) != blocked


def test_baseline_requires_same_coverage_generation_and_rejects_two_bad_runs():
    graph = snapshot()
    old = journal(header=dict(HEADER, observer="file-access"))
    skipped = lint.check(graph, RULES, baseline=graph, baseline_traces=[old], traces=[journal(OPEN, SUMMARY)])
    assert skipped["usage"][0]["skipped"] == ["coverage-changed"]
    gap = dict(SUMMARY, counts={"relative-path": 1})
    both = lint.check(graph, RULES, baseline=graph, baseline_traces=[journal(gap)], traces=[journal(OPEN, gap)])
    assert not both["baseline"]["resolved"] and not both["findings"]
    assert both["usage"][0]["skipped"] == ["current-unresolved-syscalls", "baseline-unresolved-syscalls"]


@pytest.mark.parametrize(
    "records",
    [
        [SUMMARY, SUMMARY],
        [SUMMARY, READ],
        [dict(SUMMARY, action=2)],
        [dict(SUMMARY, action=True)],
        [dict(SUMMARY, counts=[])],
        [dict(SUMMARY, counts={"other": 1})],
        [dict(SUMMARY, extra="SECRET")],
        [dict(SUMMARY, counts={"relative-path": 0})],
        [dict(SUMMARY, counts={"relative-path": True})],
        [dict(SUMMARY, counts={"failed-call": -1})],
        [dict(ACTION, action=2, mode="remote"), dict(SUMMARY, action=2)],
        [AGGREGATE],
    ],
)
def test_malformed_summary_even_outside_selection(records):
    with pytest.raises(ValueError, match="syscall|nonnegative|Observation"):
        replay(journal(*records), elements=set())


def test_version_and_missing_summary_handling():
    for version in (0, True, 2, "1"):
        with pytest.raises(ValueError, match="coverage version|nonnegative"):
            replay(journal(SUMMARY, header=dict(HEADER_V1, syscall_coverage_version=version)))
    with pytest.raises(ValueError, match="summary"):
        replay(journal(SUMMARY, header=dict(HEADER, observer="file-access")))
    for footer, expected in (
        ((dict(END, exit_code=130),), {"unfinished", "event-loss"}),
        ((FINISH, dict(STATS, dropped=2), END), {"event-loss"}),
        ((dict(FINISH, status="failed"), STATS, dict(END, exit_code=1)), {"failed"}),
        ((FINISH, STATS, END), set()),
    ):
        result = usage.analyze(journal(footer=footer))
        assert set(result["attempts"][0]["gaps"]) == expected | {"missing-syscall-summary"}
        assert providers(result)["tool.bst"]["status"] == "observed"
        assert providers(result)["lib.bst"]["status"] == "unknown"


def test_action_and_attempt_isolation():
    second = [dict(row, attempt=2) for row in (*BASE, SUMMARY, FINISH)]
    record = dict(SUMMARY, action=2, counts={"relative-path": 1})
    result = usage.analyze(journal(SUMMARY, dict(ACTION, action=2), *second, dict(READ, action=2), record))
    first, parallel = result["attempts"]
    assert first["syscall_coverage"]["actions"] == [
        {"action": 1, "counts": {}},
        {"action": 2, "counts": record["counts"]},
    ]
    assert first["unresolved"] == 1 and parallel["unresolved"] == 0
    assert providers(result)["lib.bst"]["status"] == "unknown"
    assert providers(result, 1)["lib.bst"]["status"] == "unobserved"


def test_one_incomplete_retry_blocks_edit_hint(tmp_path, capsys):
    from bst_tools.tree.usage_cli import main
    from .test_usage import DATA

    gap = dict(SUMMARY, counts={"relative-path": 1})
    retry = [dict(row, attempt=2) for row in (*BASE, gap, FINISH)]
    path = tmp_path / "retry.jsonl"
    path.write_bytes(journal(SUMMARY, FINISH, *retry, footer=(STATS, END)).getvalue())
    assert main([str(path), "--snapshot", str(DATA / "usage-graph.json"), "--only-unobserved", "--hints", "always"]) == 0
    captured = capsys.readouterr()
    assert "unobserved   lib.bst" in captured.out and "relative-path=1" in captured.out
    assert "bst-impact" not in captured.err
    with path.open("rb") as stream:
        assert not impact_report(snapshot(), "app.bst", [stream])["usage"]["eligible"]

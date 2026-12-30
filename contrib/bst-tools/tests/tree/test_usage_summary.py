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
"""Decision-only trace consumers must agree with a full, unfiltered review."""

import io
import weakref

import pytest

from bst_tools.tree import lint, trace, usage, usage_review
from bst_tools.tree.optimization import optimize

from .test_lint_usage import RULES
from .test_usage import (
    ACTION,
    END,
    EXEC,
    FINISH,
    HEADER,
    LIB,
    OPEN,
    REQUEST,
    START,
    STATS,
    TOOL,
    snapshot,
)

CONSUMER = START["element"]
OVERLAP = dict(TOOL, paths=LIB["paths"])
SUMMARY = {
    "kind": "syscall-summary",
    "attempt": 1,
    "action": 1,
    "counts": {"relative-path": 2},
}


def journal(*rows):
    return io.BytesIO(b"".join(map(trace.encode, rows)))


def full_projection(stream, **options):
    report = usage.analyze(stream, **options)
    for item in report["attempts"]:
        item["providers"] = {
            row["provider"]: row["status"]
            for row in item["dependencies"]
            if "build" in row["roles"]
        }
    return report


def decisions(graph, records):
    def stream():
        return journal(*records)

    review = usage_review.impact_report(graph, CONSUMER, [stream()])
    optimized = optimize(graph, suggest_build=CONSUMER, traces=[stream()])
    checked = lint.check(
        graph,
        RULES,
        baseline=graph,
        baseline_traces=[
            journal(HEADER, START, LIB, TOOL, ACTION, EXEC, FINISH, STATS, END)
        ],
        traces=[stream()],
    )
    assert review["usage"] == optimized["usage"]
    return review, optimized, checked


@pytest.mark.parametrize(
    "events,header,footer",
    [
        ([EXEC] * 30, HEADER, [FINISH, STATS, END]),
        ([OPEN], HEADER, [FINISH, STATS, END]),  # Protect both runtime suppliers.
        (
            [EXEC, dict(OPEN, operation="statx")],
            dict(HEADER, observer="file-access"),
            [FINISH, STATS, END],
        ),
        ([EXEC, OVERLAP, OPEN], HEADER, [FINISH, STATS, END]),
        ([OPEN, OVERLAP, OPEN], HEADER, [FINISH, STATS, END]),
        ([EXEC, dict(REQUEST, integration="lib.bst")], HEADER, [FINISH, STATS, END]),
        (
            [EXEC, SUMMARY],
            dict(HEADER, syscall_coverage_version=1),
            [FINISH, STATS, END],
        ),
        (
            [EXEC, dict(SUMMARY, counts={}), dict(ACTION, action=2)],
            dict(HEADER, syscall_coverage_version=1),
            [FINISH, STATS, END],
        ),
        (
            [EXEC, dict(ACTION, action=2, mode="remote")],
            dict(HEADER, syscall_coverage_version=1),
            [FINISH, STATS, END],
        ),
        ([EXEC], HEADER, [FINISH, dict(STATS, dropped=1), END]),
        ([EXEC], HEADER, [dict(END, exit_code=130)]),
        ([EXEC], dict(HEADER, context={"format_version": 1}), [FINISH, STATS, END]),
        (
            [EXEC, dict(ACTION, action=2), dict(OPEN, action=2)],
            HEADER,
            [FINISH, STATS, END],
        ),
        (
            [
                EXEC,
                dict(START, attempt=2),
                dict(LIB, attempt=2),
                dict(ACTION, attempt=2),
                dict(OPEN, attempt=2),
                dict(FINISH, attempt=2),
            ],
            HEADER,
            [FINISH, STATS, END],
        ),
    ],
)
def test_projection_matches_full_decisions(monkeypatch, events, header, footer):
    graph = snapshot()
    records = [header, START, LIB, TOOL, ACTION, *events, *footer]
    actual = decisions(graph, records)
    monkeypatch.setattr(usage_review, "summarize", full_projection)
    assert decisions(graph, records) == actual


@pytest.mark.parametrize(
    "tail",
    [
        [
            dict(START, element="hidden", attempt=2),
            dict(ACTION, attempt=2),
            dict(EXEC, attempt=2),
            STATS,
            END,
        ],
        [
            dict(START, element="hidden", attempt=2),
            dict(FINISH, attempt=2),
            dict(ACTION, attempt=2),
            STATS,
            END,
        ],
        [dict(START, attempt=2, key="f" * 64), STATS, END],
        [dict(START, attempt=2), dict(LIB, attempt=2, artifact="bad"), STATS, END],
        [START, STATS, END],
        [STATS],
        [END],
        [STATS, END, STATS],
    ],
)
def test_projection_checks_entire_stream(tail):
    graph = snapshot()
    records = [HEADER, START, LIB, TOOL, ACTION, EXEC, FINISH, *tail]
    with pytest.raises(ValueError) as full:
        usage.analyze(journal(*records), graph=graph, consumer=CONSUMER)
    with pytest.raises(ValueError) as compact:
        usage_review.collect(graph, CONSUMER, [journal(*records)])
    assert str(compact.value) == f"current trace 1: {full.value}"


def test_projection_enforces_input_limit_and_duplicate_runs():
    graph = snapshot()
    rows = (HEADER, START, TOOL, ACTION, EXEC, FINISH, STATS, END)
    with pytest.raises(ValueError, match="byte limit"):
        usage.summarize(
            journal(*rows), graph=graph, limit=len(journal(*rows).getvalue()) - 1
        )
    with pytest.raises(ValueError, match="Duplicate trace run"):
        usage_review.collect(graph, CONSUMER, [journal(*rows), journal(*rows)])


def test_release_selected_witnesses_before_finish(monkeypatch):
    class Text(str):
        pass

    def records(stream, limit, batch):
        yield dict(HEADER, observer="file-access")
        yield START
        yield LIB
        yield TOOL
        executable, digest = Text("sh"), Text("e" * 64)
        refs = [weakref.ref(executable), weakref.ref(digest)]
        yield dict(REQUEST, executable=executable)
        yield dict(ACTION, command_digest=digest)
        del executable, digest
        for event in (
            EXEC,
            dict(EXEC, operation="read"),
            OVERLAP,
            OPEN,
            dict(OPEN, operation="statx"),
        ):
            if event["kind"] == "stage":
                yield event
                continue
            operation = Text(event["operation"])
            refs.append(weakref.ref(operation))
            yield dict(event, operation=operation)
            del operation
        yield REQUEST
        assert all(ref() is None for ref in refs)
        yield FINISH
        yield STATS
        yield END

    monkeypatch.setattr(trace, "records", records)
    result = usage_review.collect(snapshot(), CONSUMER, [None])
    assert result["attempts"][0]["providers"] == {
        "tool.bst": "observed",
        "lib.bst": "unknown",
    }

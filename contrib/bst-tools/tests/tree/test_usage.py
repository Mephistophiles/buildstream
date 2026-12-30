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
"""Provider review must preserve positive evidence and uncertainty."""

import io
import json
from pathlib import Path

import pytest

from bst_tools.tree.model import read_snapshot
from bst_tools.tree.trace import encode
from bst_tools.tree.usage import analyze, render
from bst_tools.tree.usage_cli import main

DATA = Path(__file__).parent / "contracts"
HEADER, START, LIB, REQUEST, ACTION, OPEN, FINISH, STATS, END = [
    json.loads(line) for line in (DATA / "usage-read.jsonl").read_text().splitlines()
]
TOOL = dict(LIB, provider="tool.bst", artifact="demo/tool/" + "b" * 64, paths=["/bin/generator"])
EXEC = dict(OPEN, path="/bin/generator", operation="execve")
UNUSED = dict(LIB, provider="extra.bst", artifact="demo/extra/" + "d" * 64, paths=["/include/extra.h"])


def report(*events, stats=STATS, end=END, header=HEADER, **kwargs):
    rows = (header, *events, stats, end)
    return analyze(io.BytesIO(b"".join(map(encode, rows))), **kwargs)


def providers(result, index=0):
    return {row["provider"]: row for row in result["attempts"][index]["dependencies"]}


def snapshot():
    return read_snapshot(DATA / "usage-graph.json", level="graph")


def test_review_does_not_infer_reads_or_linkage():
    gap = {"kind": "gap", "attempt": 1, "reason": "unresolved-syscalls", "count": 3}
    events = (START, LIB, TOOL, UNUSED, ACTION, EXEC, OPEN, gap, FINISH)
    result = report(*events)
    rows = providers(result)
    assert rows["extra.bst"]["status"] == "unobserved"
    assert rows["lib.bst"]["inputs"][0]["operation"] == "openat"
    assert rows["tool.bst"]["inputs"][0]["operation"] == "execve"
    assert rows["tool.bst"]["roles"] == [] and rows["tool.bst"]["path"] is None
    assert "unresolved-syscalls" in render(result) and "review only" in render(result)
    assert list(providers(report(*events, only_unobserved=True))) == ["extra.bst"]
    assert list(providers(report(*events, filename="//include/./extra.h"))) == ["extra.bst"]
    assert not providers(report(*events, filename="/unseen"))
    assert not providers(report(*events, filename="/bin/generator", only_unobserved=True))


def test_paths_protect_every_build_root_before_filtering():
    graph = snapshot()
    events = (START, LIB, TOOL, ACTION, OPEN, FINISH)
    rows = providers(report(*events, graph=graph))
    assert rows["lib.bst"]["roles"] == ["build", "run"]
    assert rows["lib.bst"]["build_roots"] == ["lib.bst", "tool.bst"]
    assert rows["tool.bst"]["status"] == "via-runtime"
    assert not providers(report(*events, graph=graph, provider="tool.bst", only_unobserved=True))
    assert providers(report(*events, graph=graph, filename="/bin/generator"))["tool.bst"]["supplies"] == ["lib.bst"]
    graph.edges["app.bst", "lib.bst"] = frozenset(["run"])
    rows = providers(report(*events, graph=graph))
    assert rows["lib.bst"]["path"] == ["app.bst", "tool.bst", "lib.bst"]
    assert rows["lib.bst"]["roles"] == []
    graph.edges["tool.bst", "lib.bst"] = frozenset(["build"])
    rows = providers(report(*events, graph=graph))
    assert "outside-build-scope" in rows["lib.bst"]["reasons"]
    assert rows["tool.bst"]["status"] == "unknown"
    assert "inconsistent-build-scope" in rows["tool.bst"]["reasons"]
    assert list(providers(report(START, ACTION, FINISH, graph=graph))) == ["tool.bst"]


def test_dual_role_review_is_build_only():
    rows = providers(report(START, LIB, TOOL, ACTION, EXEC, FINISH, graph=snapshot()))
    assert rows["lib.bst"]["roles"] == ["build", "run"]
    assert rows["lib.bst"]["status"] == "unobserved"
    assert rows["tool.bst"]["status"] == "observed"


@pytest.mark.parametrize("reason", ["hooks", "remote", "unavailable", "no-matched-syscalls", "invalid-stage-path"])
def test_any_uncovered_action_blocks_review(reason):
    event = {"kind": "gap", "attempt": 1, "reason": reason}
    if reason in ("hooks", "remote", "unavailable"):
        event = dict(ACTION, action=2, mode=reason)
    rows = providers(report(START, LIB, TOOL, ACTION, EXEC, event, FINISH))
    assert rows["lib.bst"]["status"] == "unknown"
    assert reason in rows["lib.bst"]["reasons"]
    assert rows["tool.bst"]["status"] == "observed"


@pytest.mark.parametrize("status", ["cached", "pulled"])
def test_cache_is_unknown_even_with_graph(status):
    result = report(dict(START, status=status), graph=snapshot())
    assert len(providers(result)) == 2
    for row in providers(result).values():
        assert row["status"] == "unknown" and status in row["reasons"]


def test_no_review_for_lost_or_failed_work_or_missing_inputs():
    events = (START, LIB, TOOL, ACTION, EXEC)
    for result in (
        report(*events, FINISH, stats=dict(STATS, dropped=2)),
        report(*events, FINISH, end=dict(END, exit_code=130)),
        report(*events, dict(FINISH, status="failed")),
        report(*events),
        report(START, LIB, ACTION, FINISH),
        report(START, TOOL, ACTION, EXEC, LIB, FINISH),
        report(START, TOOL, dict(LIB, paths=[]), ACTION, EXEC, FINISH),
        report(dict(START, key=None), LIB, TOOL, ACTION, EXEC, FINISH),
    ):
        row = providers(result)["lib.bst"]
        assert row["status"] == "unknown" and row["reasons"]


def test_overlaps_are_unknown_and_previous_observations_keep_their_owner():
    conflict = dict(UNUSED, paths=LIB["paths"])
    result = report(START, LIB, TOOL, conflict, ACTION, EXEC, OPEN, FINISH, filename=OPEN["path"])
    assert result["attempts"][0]["ambiguous"][0]["provider"] is None
    assert set(providers(result)) == {"extra.bst", "lib.bst"}
    assert all(row["status"] == "unknown" for row in providers(result).values())
    result = report(START, LIB, ACTION, OPEN, conflict, FINISH)
    assert providers(result)["lib.bst"]["status"] == "observed"
    assert providers(result)["extra.bst"]["status"] == "unknown"


def test_retries_and_parallel_consumers_do_not_share_witnesses():
    second = [dict(event, attempt=2) for event in (START, LIB, TOOL, ACTION, EXEC, FINISH)]
    third = [dict(event, attempt=3) for event in (dict(START, element="other.bst"), LIB, ACTION, OPEN, FINISH)]
    events = (START, LIB, ACTION, OPEN, dict(FINISH, status="failed"), *second, *third)
    result = report(*events, provider="lib.bst")
    assert [providers(result, i)["lib.bst"]["status"] for i in range(3)] == ["observed", "unobserved", "observed"]
    assert len(report(*events, consumer="app.bst")["attempts"]) == 2
    assert len(report(*events, graph=snapshot(), consumer="app.bst")["attempts"]) == 2
    with pytest.raises(ValueError, match="mismatched key"):
        report(*events, graph=snapshot())
    with pytest.raises(ValueError, match="mismatched key"):
        report(START, dict(LIB, artifact=TOOL["artifact"]), ACTION, OPEN, FINISH, graph=snapshot())


@pytest.mark.parametrize(
    "options", [["--max-bytes", "10"], ["--file", "relative.h"], ["--file", "/a/../b"], ["--consumer", "missing.bst"]]
)
def test_bad_queries_do_not_emit_partial_reports(options, capsys):
    assert main([str(DATA / "trace.jsonl"), *options]) == 2
    output = capsys.readouterr()
    assert output.err and not output.out


def test_staging_order_overlaps_and_coverage_survive_filtering(tmp_path):
    import tarfile
    from bst_tools.blame.index import collect

    path = OPEN["path"]
    stages = [dict(event, paths=[path]) for event in (TOOL, UNUSED, LIB)]
    archives = {}
    for stage in stages:
        owner = stage["provider"]
        archive = tmp_path / owner
        with tarfile.open(archive, "w") as bundle:
            bundle.addfile(tarfile.TarInfo(path.lstrip("/")))
        archives[owner] = archive
    index, coverage = collect(None, None, path, archives=archives)
    assert coverage["complete"]
    owners = {item["element"] for item in index[path]}
    events = (START, stages[0], stages[0], ACTION, OPEN, *stages[1:], OPEN, dict(OPEN, operation="read"), FINISH)
    header = dict(HEADER, observer="file-access")
    result = report(*events, filename=path, header=header, stats=dict(STATS, dropped=2))
    (item,) = result["attempts"]
    assert owners == set(providers(result)) == {"extra.bst", "lib.bst", "tool.bst"}
    assert [s["provider"] for s in item["staged_owners"]] == ["tool.bst", "tool.bst", "extra.bst", "lib.bst"]
    assert [s["after_action"] for s in item["staged_owners"]] == [0, 0, 1, 1]
    assert item["coverage"] == "partial" and "event-loss" in item["gaps"]
    assert item["ambiguous"][0]["provider"] is None and item["ambiguous_files"][0]["provider"] is None
    assert providers(result)["tool.bst"]["inputs"] == [
        dict(action=1, operation="openat", path=path, provider="tool.bst", artifact=TOOL["artifact"])
    ]
    assert providers(result)["lib.bst"]["status"] == "unknown"
    filtered = report(*events, filename=path, header=header, provider="extra.bst")
    assert set(providers(filtered)) == {"extra.bst"}
    assert filtered["attempts"][0]["staged_owners"] == item["staged_owners"]
    assert "staged after action 1" in render(filtered)


def test_same_provider_different_artifact_remains_ambiguous():
    result = report(START, LIB, dict(LIB, artifact="demo/lib/other"), ACTION, OPEN, FINISH, filename=OPEN["path"])
    assert result["attempts"][0]["ambiguous"][0]["artifact"] is None
    assert "overlapping-path" in providers(result)["lib.bst"]["reasons"]


def test_candidate_prefixes_track_each_observation_and_attempt():
    from bst_tools.tree.trace import replay
    from .test_contracts import check

    path = OPEN["path"]
    other = dict(TOOL, paths=[path])
    changed = dict(LIB, artifact="demo/lib/another")
    late = dict(UNUSED, paths=[path])
    parallel = [dict(event, attempt=2) for event in (dict(START, element="other.bst"), other, LIB, ACTION, OPEN)]
    retry = [dict(event, attempt=3) for event in (START, other, ACTION, OPEN, FINISH)]
    header = dict(HEADER, observer="file-access")
    events = (
        START, LIB, LIB, ACTION, OPEN, *parallel, other, other, dict(OPEN, operation="read"),
        changed, dict(ACTION, action=2), dict(OPEN, action=2), late,
        dict(FINISH, status="failed"), *retry,
    )
    data = b"".join(map(encode, (header, *events, STATS, dict(END, exit_code=1))))
    trace = replay(io.BytesIO(data))
    usage = analyze(io.BytesIO(data), filename=path)
    check("bst-trace", trace)
    check("bst-usage", usage)
    first, unfinished, retried = usage["attempts"]
    assert first["owner_candidates"] == trace["attempts"][0]["owner_candidates"]
    owners = first["owner_candidates"][path]
    assert owners == [{key: stage[key] for key in ("provider", "artifact")} for stage in (LIB, other, changed)]
    assert [s["provider"] for s in first["staged_owners"]] == [
        "lib.bst", "lib.bst", "tool.bst", "tool.bst", "lib.bst", "extra.bst"
    ]
    unique, conflict = trace["attempts"][0]["inputs"]
    assert unique["artifact"] == LIB["artifact"] and "candidate_count" not in unique
    assert conflict == first["ambiguous"][0] and conflict["candidate_count"] == 3
    assert conflict["provider"] is None and conflict["artifact"] is None
    assert first["ambiguous_files"][0]["candidate_count"] == 2
    assert unfinished["status"] == "unfinished" and unfinished["owner_candidates"][path] == owners[1::-1]
    assert "owner_candidates" not in retried and providers(usage, 2)["tool.bst"]["status"] == "observed"
    text = render(usage)
    assert "owners 1 through 2" in text and "owners 1 through 3" in text and "owners 1 through 4" not in text
    assert "owner 4   staged after action 2   extra.bst" in text
    filtered = analyze(io.BytesIO(data), consumer="app.bst", filename="/different")
    assert all("owner_candidates" not in item for item in filtered["attempts"])

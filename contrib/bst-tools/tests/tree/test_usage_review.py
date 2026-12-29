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
"""Trace-constrained simulations, including joins, retries and multiple targets."""

import copy
import io
import json
import sys
from pathlib import Path

import pytest
from .test_optimize import history
from .test_semantic import graph

from bst_tools.tree.impact_cli import main as impact_cli
from bst_tools.tree.model import read_snapshot
from bst_tools.tree.optimize import main as optimize_cli
from bst_tools.tree.optimize import optimize
from bst_tools.tree.trace import encode
from bst_tools.tree.usage_review import impact_report

DATA = Path(__file__).parent / "contracts"
SNAPSHOT = str(DATA / "usage-graph.json")
TOOL = str(DATA / "usage-tool.jsonl")
LIB = str(DATA / "usage-read.jsonl")


def project():
    g = graph(
        {
            ("image", "app"): ["run"],
            ("app", "compiler"): ["build"],
            ("app", "first"): ["build"],
            ("app", "second"): ["build"],
            ("app", "dual"): ["build", "run"],
            ("app", "not-staged"): ["build"],
            ("compiler", "headers"): ["run"],
            ("first", "shared"): ["run"],
            ("second", "shared"): ["run"],
            ("shared", "bootstrap"): ["build"],
            ("other", "first"): ["build"],
        },
        targets=["image", "other"],
    )
    g.metadata.update(read_snapshot(SNAPSHOT).metadata)
    for node in g.nodes.values():
        node["key"] = "a" * 64
    return g


def journal(*, run="one", extra=(), dropped=0, failed=False):
    key = "a" * 64
    header = json.loads(Path(TOOL).read_text().splitlines()[0])
    rows = [dict(header, run_id=run, targets=["image"])]
    for index, files in enumerate([["headers"], *extra], 1):
        rows.append({"kind": "attempt", "element": "app", "status": "started", "attempt": index, "key": key})
        for name in ("compiler", "headers", "first", "second", "shared", "dual"):
            rows.append(
                {
                    "kind": "stage",
                    "attempt": index,
                    "provider": name,
                    "paths": ["/" + name],
                    "artifact": f"demo/{name}/{key}",
                }
            )
        rows.append({"kind": "action", "attempt": index, "action": 1, "mode": "syscalls", "command_digest": key})
        for name in files:
            rows.append({"kind": "input", "attempt": index, "action": 1, "path": "/" + name, "operation": "openat"})
        rows.append({"kind": "finish", "attempt": index, "status": "failed" if failed else "success"})
    rows.extend([{"kind": "stats", "dropped": dropped}, {"kind": "end", "exit_code": int(failed)}])
    return io.BytesIO(b"".join(map(encode, rows)))


def test_same_local_losses_and_global_cost_across_nested_targets():
    g = project()
    original = copy.deepcopy(g.as_dict())
    times = history({name: 2 for name in g.nodes})
    report = impact_report(g, "app", [journal()], scope="run", history=times)
    optimized = optimize(g, suggest_build="app", traces=[journal()], history=times, jobs=2)
    assert report["usage"] == optimized["usage"]
    review = report["usage"]
    assert review["eligible"] == ["dual", "first", "second"]
    assert review["attempts"][0]["providers"]["compiler"] == "via-runtime"
    assert review["attempts"][0]["providers"]["not-staged"] == "unknown"
    assert review["edits"][0] == {"provider": "dual", "before": ["build", "run"], "after": ["run"]}
    assert review["build_inputs"]["removed"] == ["dual", "first", "second", "shared"]
    assert all(not row["scopes"]["run"]["removed"] for row in report["targets"])
    # The other root still needs first, shared and bootstrap. Dual retains its runtime role.
    assert report["estimate"]["serial_seconds"] == 2
    assert optimized["scenario"]["avoided"]["elements"] == ["second"]
    assert optimized["scenario"]["scheduled_saved_seconds"] is not None
    assert g.as_dict() == original


def test_filter_before_top_and_recompute_combined_savings():
    g = project()
    times = history({"compiler": 900, "first": 2, "second": 7, "bootstrap": 3, "shared": 5})
    opts = {"targets": ["image"], "suggest_build": "app", "history": times}
    one = optimize(g, traces=[journal()], limit=1, **opts)
    assert one["suggestions"]["total"] == 3
    assert one["usage"]["edits"] == [{"provider": "second", "before": ["build"], "after": []}]
    assert one["usage"]["build_inputs"]["retained"] == [{"name": "shared", "path": ["app", "first", "shared"]}]
    assert one["scenario"]["avoided"]["serial_seconds"] == 7
    batch = optimize(g, traces=[journal()], **opts)
    assert batch["scenario"]["avoided"]["serial_seconds"] == 17
    assert sum(e["savings"]["avoided"]["serial_seconds"] for e in batch["suggestions"]["edits"]) == 9
    result = impact_report(g, "app", [journal()], targets=["image"], history=times[:-1])
    assert result["estimate"]["serial_seconds"] is None
    assert result["estimate"]["missing"] == ["shared"]


def test_positive_or_unknown_in_any_attempt_vetoes_selection():
    g = project()
    result = optimize(g, suggest_build="app", traces=[journal(extra=[["shared"]]), journal(run="two")])
    assert result["usage"]["eligible"] == ["dual"]
    assert len(result["usage"]["attempts"]) == 3
    for other in (
        journal(run="loss", dropped=1),
        journal(run="failed", failed=True),
        journal(run="all", extra=[["shared", "dual"]]),
    ):
        result = optimize(g, suggest_build="app", traces=[journal(), other])
        assert result["usage"]["edits"] == result["suggestions"]["edits"] == []
        assert "scenario" not in result
    empty = impact_report(g, "app", [journal(dropped=1)])
    assert empty["removals"] == {"edges": [], "elements": []}
    assert not empty["usage"]["build_inputs"]["removed"]


@pytest.mark.parametrize("command", [impact_cli, optimize_cli])
def test_installed_modes_stdin_and_conflicting_evidence(command, capsys, monkeypatch):
    args = ["--snapshot", SNAPSHOT, "--suggest-build", "app.bst", "--trace", TOOL]
    assert command(args) == 0
    text = capsys.readouterr().out
    assert "build+run -> run" in text and "app.bst -> tool.bst -> lib.bst" in text
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(Path(LIB).read_bytes())))
    assert command([*args, "--trace", "-", "--format", "json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["usage"]["eligible"] == [] and result["usage"]["edits"] == []


@pytest.mark.parametrize("command", [impact_cli, optimize_cli])
@pytest.mark.parametrize(
    "flags",
    [
        ["--trace", TOOL],
        ["--trace", TOOL, "--suggest-build", "app.bst"],
        ["--snapshot", SNAPSHOT, "--trace", TOOL],
        ["--snapshot", "-", "--trace", "-", "--suggest-build", "app.bst"],
        *[
            ["--snapshot", SNAPSHOT, "--trace", TOOL, "--suggest-build", "app.bst", *flags]
            for flags in (
                ["--trace", TOOL],
                ["--check"],
                ["--remove", "lib.bst"],
                ["--target", "tool.bst"],
            )
        ],
    ],
)
def test_reject_incompatible_queries(command, flags, capsys):
    assert command(flags) == 2
    captured = capsys.readouterr()
    assert captured.err and not captured.out


def test_untrusted_or_mismatched_traces():
    g = read_snapshot(SNAPSHOT)
    raw = Path(TOOL).read_bytes()
    for data in [b"{}", raw.replace(b"b" * 64, b"c" * 64), raw.replace(b"a" * 64, b"d" * 64), raw[:-10]]:
        with pytest.raises(ValueError):
            optimize(g, suggest_build="app.bst", traces=[io.BytesIO(data)])
    with pytest.raises(ValueError, match="matching attempt"):
        optimize(g, suggest_build="app.bst", traces=[])
    with pytest.raises(ValueError, match="strict snapshot"):
        g.metadata["strict"] = False
        impact_report(g, "app.bst", [io.BytesIO(raw)])

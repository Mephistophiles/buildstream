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
import sys

import pytest
from .test_rebuild import graph

from bst_tools.tree.build_history import estimate, read_history, validate
from bst_tools.tree.build_history_cli import main
from bst_tools.tree.headless import main_rebuild
from bst_tools.tree.impact_cli import main as impact
from bst_tools.tree.model import write_snapshot


def event(name, elapsed, action="build", status="SUCCESS"):
    return f"[{elapsed}][deadbeef][{action:>8}:{name:<30}] {status} demo/abc/deadbeef-{action}.20260401-000000.log\n"


def history(tmp_path, rows):
    path = tmp_path / "time.json"
    data = {"format_version": 1, "measurements": [{"element": n, "seconds": s} for n, s in rows]}
    path.write_text(json.dumps(data))
    return str(path)


def test_native_log_merge_precision_and_failed_merge(tmp_path, monkeypatch, capsys):
    log = tmp_path / "one.log"
    log.write_text(
        event("base.bst", "00:00:00")
        + event("sdk.bst:lib/foo.bst", "123:00:04.123456")
        + event("tool.bst", "00:01:00", "pull")
        + event("tool.bst", "00:01:00", status="FAIL")
        + event("tool.bst", "00:01:00", status="SKIPPED")
        + "[00:05:12][deadbeef][   build:base.bst] SUCCESS Staging sources\n"
    )
    out = str(tmp_path / "history.json")
    assert main([str(log), "-o", out]) == 0
    assert read_history(out) == [
        {"element": "base.bst", "seconds": 0, "resolution_seconds": 1},
        {"element": "sdk.bst:lib/foo.bst", "seconds": 442804.123456, "resolution_seconds": 1e-6},
    ]
    monkeypatch.setattr(sys, "stdin", io.StringIO(event("base.bst", "00:03:00")))
    assert main(["-", "--merge", out, "-o", out]) == 0
    rows = read_history(out)
    assert len(rows) == 3 and rows[-1]["seconds"] == 180
    assert main([str(log), "absent.log", "--merge", out, "-o", out]) == 2
    assert read_history(out) == rows
    assert main([str(log), "-o", str(log)]) == 2
    log.write_text(event("base.bst", "00:00:01", "pull"))
    assert main([str(log)]) == 0
    captured = capsys.readouterr()
    assert "no successful" in captured.err
    assert json.loads(captured.out)["measurements"] == []


@pytest.mark.parametrize("value", [True, -1, None, "1", float("inf"), float("nan"), 10**400])
def test_bad_duration(value):
    with pytest.raises(ValueError, match="seconds"):
        validate({"format_version": 1, "measurements": [{"element": "lib.bst", "seconds": value}]})


def test_serial_critical_path_and_cli_contract(tmp_path, capsys):
    snapshot = tmp_path / "v1.json"
    write_snapshot(graph(), snapshot)
    args = ["image.bst", "vfs.bst", "--snapshot", str(snapshot)]
    timing = history(
        tmp_path,
        [
            ("vfs.bst", 0),
            ("a.bst", 2),
            ("a.bst", 4),
            ("a.bst", 300),
            ("b.bst", 7),
            ("image.bst", 1),
            ("side.bst", 500),
        ],
    )
    assert main_rebuild(args + ["--format", "json"]) == 0
    original = json.loads(capsys.readouterr().out)
    assert "estimate" not in original
    args += ["--build-history", timing]
    assert main_rebuild(args) == 0
    output = capsys.readouterr()
    assert output.out == "vfs.bst a.bst b.bst image.bst\n"
    assert "4/4 covered" in output.err and "Critical path   8s" in output.err
    assert main_rebuild(args + ["--format", "json"]) == 0
    output = capsys.readouterr()
    assert not output.err
    report = json.loads(output.out)
    result = report.pop("estimate")
    assert original == report
    assert result["serial_seconds"] == 12 and result["critical_path_seconds"] == 8
    assert result["known_min_seconds"] == 10 and result["known_max_seconds"] == 308
    assert result["elements"]["a.bst"]["samples"] == 3
    assert result["single_sample"] == ["vfs.bst", "b.bst", "image.bst"]
    assert main_rebuild(args + ["--scope", "run", "--format", "json"]) == 1
    assert json.loads(capsys.readouterr().out)["estimate"]["serial_seconds"] == 0
    assert main_rebuild(args[:-1] + [str(snapshot)]) == 2
    assert not capsys.readouterr().out


def test_unknown_is_distinct_from_zero():
    assert estimate(["a"], [])["known_seconds"] is None
    zero = [{"element": "a", "seconds": 0, "resolution_seconds": 1}]
    result = estimate(["a", "a", "b"], zero, edges=[])
    assert result["missing"] == ["b"] and result["selected"] == 2
    assert result["serial_seconds"] is None and result["critical_path_seconds"] is None
    assert result["known_seconds"] == 0 and result["known_max_seconds"] == 1
    assert estimate(["a"], zero)["serial_seconds"] == 0


def test_impact_counts_shared_changed_key_once(tmp_path, capsys):
    old, new = tmp_path / "old.json", tmp_path / "new.json"
    g = graph()
    g.nodes["vfs.bst"]["key"] = "old"
    write_snapshot(g, old)
    g.nodes["vfs.bst"]["key"] = "new"
    write_snapshot(g, new)
    timing = history(tmp_path, [("vfs.bst", 3), ("outside.bst", 15)])
    args = [str(old), str(new), "--build-history", timing, "--check"]
    assert impact(args + ["--format", "json"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert len(report["targets"]) == 2
    assert report["estimate"]["serial_seconds"] == 3 and report["estimate"]["selected"] == 1
    assert impact(args) == 1
    assert "1/1 covered" in capsys.readouterr().out
    assert impact(args + ["--scope", "run"]) == 0
    assert "0/0 covered" in capsys.readouterr().out
    assert impact(["--snapshot", str(old), "--remove", "vfs.bst", "--build-history", timing]) == 2

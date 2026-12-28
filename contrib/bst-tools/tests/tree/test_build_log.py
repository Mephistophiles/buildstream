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
from .test_build_history import event
from .test_plan import observed

from bst_tools.tree.build_log import compare_log, read_log
from bst_tools.tree.model import write_snapshot
from bst_tools.tree.plan import plan
from bst_tools.tree.plan_cli import main

START = "[--:--:--][        ][    main:core activity                 ] START   Build\n"
END = "[00:01:04][        ][    main:core activity                 ] SUCCESS Build\n"


def logged(tmp_path, text):
    path = tmp_path / "build.log"
    path.write_text(text)
    return read_log(path)


def test_mixed_session(tmp_path):
    g = observed()
    g.cache_state["bootstrap.bst"] = "cached"
    result = compare_log(
        plan(g),
        logged(
            tmp_path,
            START
            + event("compiler.bst", "00:00:03", "pull")
            + event("bootstrap.bst", "00:00:00")
            + event("app.bst", "00:00:02.500000")
            + event("external.bst", "00:00:03")
            + "[00:00:05][deadbeef][   build:sub:lib.bst ] SUCCESS Staging files\n"
            + END,
        ),
    )
    assert result["matched"] == ["app.bst"]
    assert result["pulled"] == ["compiler.bst"]
    assert result["unexpected"] == ["bootstrap.bst", "external.bst"]
    assert result["skipped"] == ["sub:lib.bst"]
    assert result["elements"]["app.bst"]["build_seconds"] == 2.5
    assert result["elements"]["compiler.bst"]["pull_seconds"] == 3
    assert result["elements"]["bootstrap.bst"]["predicted"] == "cached"
    assert result["elements"]["bootstrap.bst"]["build_seconds"] == 0
    assert result["elapsed_seconds"] == 64 and not result["consistent"]


def test_partial_or_failed_run_does_not_infer_skips(tmp_path):
    g = observed()
    log = START + event("compiler.bst", "00:00:02", status="FAIL") + event("app.bst", "00:00:01", "pull", "SKIPPED")
    for suffix in ("", END.replace("SUCCESS", "FAIL")):
        result = compare_log(plan(g), logged(tmp_path, log + suffix))
        assert not result["consistent"] and not result["skipped"]
        assert result["failed"] == ["compiler.bst"]
        assert result["unobserved"] == ["app.bst", "bootstrap.bst", "sub:lib.bst"]
    result = compare_log(
        plan(g),
        logged(tmp_path, log + event("compiler.bst", "00:00:03") + event("app.bst", "00:00:00", status="SKIPPED")),
    )
    assert result["matched"] == ["compiler.bst"] and not result["failed"]
    assert result["skipped"] == ["app.bst"]


@pytest.mark.parametrize("text", ["", "invalid", START + END + START + END])
def test_bad_input(tmp_path, text):
    with pytest.raises(ValueError):
        logged(tmp_path, text)


def test_repeated_builds_and_keys(tmp_path):
    g = observed()
    g.nodes["app.bst"]["key"] = "a" * 64
    g.edges.clear()
    report = plan(g, deps="none")
    line = event("app.bst", "00:00:09")
    result = compare_log(report, logged(tmp_path, START + line + END))
    assert result["key_mismatch"] == ["app.bst"] and not result["consistent"]
    line = line.replace("deadbeef", "aaaaaaaa")
    result = compare_log(report, logged(tmp_path, START + line * 2 + END))
    assert result["elements"]["app.bst"]["build_seconds"] == 18 and not result["consistent"]
    assert compare_log(report, logged(tmp_path, START + line + END))["consistent"]


def test_saved_plan_snapshot_and_cli_check(tmp_path, capsys, monkeypatch):
    snapshot = tmp_path / "pre.json"
    saved = tmp_path / "prediction.json"
    log = tmp_path / "build.log"
    write_snapshot(observed(), snapshot)
    args = ["--snapshot", str(snapshot), "--format", "json"]
    assert main(args) == 0
    saved.write_text(capsys.readouterr().out)
    events = "".join(event(name, "00:00:01") for name in observed().nodes)
    log.write_text(START + events + END)
    opts = ["--actual", str(log), "--check"]
    assert main(args + opts) == 0
    actual = json.loads(capsys.readouterr().out)["actual"]
    assert len(actual["matched"]) == 4 and actual["consistent"]
    from_saved = ["--from-plan", str(saved)]
    assert main(from_saved + opts + ["--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["actual"] == actual
    monkeypatch.setattr(sys, "stdin", io.StringIO(START + END))
    assert main(from_saved + ["--actual", "-", "--check"]) == 1
    assert "Skipped" in capsys.readouterr().out
    log.write_text(START + events)
    assert main(from_saved + opts) == 1
    assert "partial" in capsys.readouterr().out
    for invalid in [opts, from_saved, from_saved + opts + ["--cold"], ["--snapshot", "-", "--actual", "-"]]:
        assert main(invalid) == 2
        assert not capsys.readouterr().out
    malformed = json.loads(saved.read_text())
    malformed["build"].append("app.bst")
    saved.write_text(json.dumps(malformed))
    assert main(from_saved + opts) == 2
    assert "duplicate" in capsys.readouterr().err

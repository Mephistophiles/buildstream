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
"""Project loading must be explicit, bounded and separate from metadata checks."""

import json
import sys

import pytest

from bst_tools.core.process import Execution
from bst_tools.core.runtime import BstRuntime
from bst_tools.tree import doctor, doctor_project

from .test_contracts import check


def report(capsys):
    raw = capsys.readouterr().out
    assert "PRIVATE" not in raw
    result = json.loads(raw)
    check("bst-doctor", result)
    return result["versions"], {c["id"]: c for c in result["checks"]}


def test_only_list_plugins_on_request(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(
        doctor_project, "plugin_inventory", lambda: [("demo", "1.0+PRIVATE", [])]
    )
    monkeypatch.setattr(
        doctor_project, "probe", lambda *a, **k: pytest.fail("unexpected project load")
    )
    monkeypatch.setattr(doctor, "_live_bst", lambda *a: None)
    doctor.main(["--json"])
    versions, checks = report(capsys)
    assert "plugin.demo" not in versions and "project.live" not in checks
    profile = tmp_path / "PRIVATE"
    args = ["--json", "--plugins", str(profile), "--check"]
    profile.write_text("Demo==1.0+PRIVATE")
    assert doctor.main(args) == 0
    versions, checks = report(capsys)
    assert (
        versions["plugin.demo"] == "1.0"
        and checks["plugins.pin.demo"]["status"] == "ok"
    )
    profile.write_text("Demo==1.1\nnew_pkg==1")
    assert doctor.main(args) == 1
    _, checks = report(capsys)
    assert "differs" in checks["plugins.pin.demo"]["detail"]
    assert "Missing" in checks["plugins.pin.new-pkg"]["detail"]


@pytest.mark.parametrize("shared", [False, True])
def test_probe_both_environments(monkeypatch, tmp_path, capsys, shared):
    calls = []

    def invoke(args, **kw):
        calls.append(args)
        assert kw["timeout"] == 2 and kw["limit"] == 256 * 1024
        assert args[-2:] == ["--", "PRIVATE.bst"]
        assert args[args.index("-C") + 1] == str(tmp_path)
        assert args[args.index("--option") + 1 :][:2] == ["key", "PRIVATE"]
        if args[0] == "/PRIVATE/bst":
            return Execution(0, "PRIVATE.bst")
        assert args[:2] == [sys.executable, "-c"] and kw["cwd"] == sys.prefix
        return Execution(
            1, stderr="PRIVATE: No package metadata was found for Demo_Pkg\nPRIVATE"
        )

    monkeypatch.setattr(doctor_project, "CommandRunner", lambda: invoke)
    monkeypatch.setattr(doctor_project, "own_bst", lambda path: shared)
    monkeypatch.setattr(
        doctor, "_live_bst", lambda *a: BstRuntime("/PRIVATE/bst", "explicit")
    )
    monkeypatch.setattr(doctor, "version", lambda name: doctor.LIVE_BST_VERSION)
    monkeypatch.setattr(doctor.sys, "platform", "linux")
    monkeypatch.setattr(doctor.doctor_probe, "capabilities", lambda *a: False)
    args = [
        "--json",
        "--check",
        "-C",
        str(tmp_path),
        "--option",
        "key",
        "PRIVATE",
        "--probe-project",
        "PRIVATE.bst",
        "--timeout",
        "2",
    ]
    assert doctor.main(args) == (0 if shared else 1)
    _, checks = report(capsys)
    assert checks["project.live"]["status"] == "ok"
    assert checks["project.recorder"]["status"] == ("ok" if shared else "blocked")
    assert len(calls) == (1 if shared else 2)
    if not shared:
        assert "demo-pkg" in checks["project.recorder"]["detail"]


@pytest.mark.parametrize(
    "execution, status, message",
    [
        (Execution(None, timed_out=True), "unknown", "timed out"),
        (Execution(0, truncated=True), "unknown", "limit"),
        (Execution(0), "unknown", "no target"),
        (
            Execution(1, stderr="PRIVATE package-version-conflict"),
            "blocked",
            "version conflicts",
        ),
        (Execution(1, stderr="PRIVATE plugin-not-found"), "blocked", "entry point"),
    ],
)
def test_inconclusive_or_failed_load(execution, status, message, monkeypatch):
    monkeypatch.setattr(
        doctor_project, "CommandRunner", lambda: lambda *a, **k: execution
    )
    actual, detail = doctor_project._load(["bst"], 1)
    assert actual == status and message in detail and "PRIVATE" not in detail


@pytest.mark.parametrize(
    "args", [["--offline", "--plugins", "pins"], ["-C", "."], ["--option", "a", "b"]]
)
def test_reject_unrequested_project(args, monkeypatch):
    monkeypatch.setattr(doctor, "host", lambda *a: pytest.fail("unexpected host probe"))
    assert doctor.main(args) == 2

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
"""Public diagnostic artifacts must never include raw local or project data."""

import json
from pathlib import Path
from types import SimpleNamespace
import subprocess

import pytest

from bst_tools.core.process import Execution
from bst_tools.tree import doctor, doctor_probe, trace_cli
from bst_tools.tree.trace import encode
from bst_tools.tree.trace_backend import observer_gaps
from .test_contracts import check

DATA = Path(__file__).parent / "contracts"


def checks(result):
    return {c["id"]: c for c in result["checks"]}


def journal(tmp_path, *gaps, mode="unavailable", staged=False):
    rows = [json.loads(line) for line in (DATA / "trace.jsonl").read_bytes().splitlines()]
    rows[0].update(run_id="PRIVATE", targets=["PRIVATE.bst"], bst_version="2.8.0+PRIVATE", observer="file-access")
    rows[1]["element"] = "PRIVATE.bst"
    rows[2].update(
        provider="PRIVATE.bst", artifact="PRIVATE", paths=["/PRIVATE/bin/strace" if staged else "/PRIVATE/bin/cc"]
    )
    rows[3]["executable"] = "PRIVATE"
    rows[4].update(mode=mode, command_digest="PRIVATE")
    rows[5:6] = [dict(kind="gap", attempt=1, reason=gap) for gap in gaps]
    path = tmp_path / "PRIVATE.jsonl"
    path.write_bytes(b"".join(map(encode, rows)))
    return str(path)


@pytest.mark.parametrize(
    "caps,staged,env,expected",
    [
        ([], True, {"PATH": "/bin"}, ["missing-bind-mount"]),
        (["bind-mount"], False, {"PATH": "/bin"}, ["missing-sandbox-strace"]),
        ([], False, {"PATH": "/bin"}, ["missing-bind-mount", "missing-sandbox-strace"]),
        (["bind-mount"], True, {}, ["sandbox-path-unset"]),
        (["bind-mount"], True, {"PATH": "/bin"}, []),
    ],
)
def test_sandbox_prerequisites(caps, staged, env, expected):
    sandbox = SimpleNamespace(re_remote=False, _capabilities=caps, _has_command=lambda name, env: staged)
    assert observer_gaps(sandbox, env) == expected
    sandbox.re_remote = True
    assert observer_gaps(sandbox, env) == ["remote-cache"]


@pytest.mark.parametrize(
    "reason",
    [
        "missing-sandbox-strace",
        "missing-host-strace",
        "host-strace-runtime",
        "missing-bind-mount",
        "buildbox-run-failed",
        "trace-fifo-failed",
        "sandbox-path-unset",
        "remote-cache",
        "missing-strace-or-bind-mount",
    ],
)
def test_diagnostics_and_hints(tmp_path, reason, capsys):
    path = journal(tmp_path, reason, staged=True)
    assert doctor.main(["--offline", "--trace", path, "--json", "--check"]) == 1
    data = capsys.readouterr().out
    assert "PRIVATE" not in data
    report = json.loads(data)
    check("bst-doctor", report)
    item = checks(report)["trace." + reason]
    assert item["action"]
    assert item["status"] == ("unknown" if reason == "missing-strace-or-bind-mount" else "blocked")
    assert report["journal"]["staged_strace_attempts"] == 1
    assert report["journal"]["sample_attempts"] == {reason: [1]}
    assert trace_cli.main(["--replay", path, "--json", "--hints", "always"]) == 0
    err = capsys.readouterr().err
    assert "bst-doctor --trace" in err
    if reason == "missing-sandbox-strace":
        assert "sandbox PATH" in err and "bind-mount" not in err
    if reason == "missing-bind-mount":
        assert "does not advertise bind-mount" in err


def test_private_report_and_untrusted_markers(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(doctor, "host", lambda *a: pytest.fail("offline must not run host probes"))
    monkeypatch.setenv("PRIVATE", "PRIVATE")
    path = journal(tmp_path, "PRIVATE")
    log = tmp_path / "PRIVATE.log"
    log.write_text(
        "bwrap: Can't bind mount /home/PRIVATE: Operation not permitted\nstrace: ptrace: Permission denied PRIVATE\n"
    )
    output = tmp_path / "doctor.json"
    args = ["--offline", "--trace", path, "--element", "PRIVATE.bst", "--log", str(log), "--report", str(output)]
    assert doctor.main(args) == 0
    captured = capsys.readouterr()
    assert not captured.out and "PRIVATE" not in captured.err
    assert output.stat().st_mode & 0o777 == 0o600
    raw = output.read_bytes()
    assert all(value not in raw for value in (b"PRIVATE", b"/home/", b"app.bst", b"aaaaaaaaaaaaaa", b"demo/lib"))
    report = json.loads(raw)
    check("bst-doctor", report)
    assert "log.mount" in checks(report) and "log.ptrace" in checks(report)
    assert report["journal"]["gaps"] == {"other": 1}
    assert doctor.main(args) == 2
    assert output.read_bytes() == raw


@pytest.mark.parametrize("case", ["invalid", "short", "missing", "limit", "element"])
def test_bad_input_still_saves_actionable_report(tmp_path, case, capsys):
    path = tmp_path / "PRIVATE"
    args = ["--offline", "--trace", str(path), "--json"]
    if case != "missing":
        raw = (DATA / "trace.jsonl").read_bytes()
        path.write_bytes(b'{"PRIVATE":true}\n' if case == "invalid" else raw[:-4] if case == "short" else raw)
    if case == "limit":
        args += ["--max-bytes", "128"]
    if case == "element":
        args += ["--element", "PRIVATE"]
    assert doctor.main(args) == 2
    data = capsys.readouterr().out
    assert "PRIVATE" not in data
    report = json.loads(data)
    assert report["journal"] is None and checks(report)["trace.input"]["action"]
    check("bst-doctor", report)


@pytest.mark.parametrize(
    "mode,expected", [("remote", "trace.remote"), ("hooks", "trace.hooks"), ("syscalls", "trace.reads")]
)
def test_mode_diagnosis(tmp_path, mode, expected, capsys):
    assert doctor.main(["--offline", "--trace", journal(tmp_path, mode=mode), "--json", "--check"]) == 1
    assert expected in checks(json.loads(capsys.readouterr().out))


def test_cache_and_lost_events(tmp_path, capsys):
    rows = [json.loads(line) for line in (DATA / "trace.jsonl").read_bytes().splitlines()]
    path = tmp_path / "warm.jsonl"
    rows[1]["status"] = "cached"
    rows[-2]["dropped"] = 2
    path.write_bytes(b"".join(map(encode, rows[:2] + rows[-2:])))
    assert doctor.main(["--offline", "--trace", str(path), "--json", "--check"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["journal"]["dropped"] == 2
    assert {"trace.cache", "trace.event-loss"} <= checks(report).keys()


@pytest.mark.parametrize("cap,ok", [("bind-mount", True), ("no-bind-mount", False), ("", False)])
def test_resolved_runner_not_host_guess(monkeypatch, cap, ok):
    calls = []

    def invoke(args, **kwargs):
        calls.append(args)
        if args[1] == "-c":
            return Execution(0, "bundled\n/PRIVATE/buildbox-run\n")
        assert args[0] == "/PRIVATE/buildbox-run"
        return Execution(0, cap + "\n" if args[1] == "--capabilities" else "/PRIVATE/runner 1.4.15\n")

    monkeypatch.setattr(doctor_probe, "CommandRunner", lambda: invoke)
    versions = {}
    results = []
    assert doctor_probe.capabilities(lambda *a: results.append(a), versions, 2) == ok
    assert versions["buildbox-run"] == "1.4.15"
    assert "PRIVATE" not in str(results)
    assert results[-1][0:2] == ("trace.bind-mount", "ok" if ok else "blocked")


def test_probe_is_explicit_and_independent(tmp_path, monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(doctor, "host", lambda *a: True)
    monkeypatch.setattr(
        doctor_probe,
        "probe",
        lambda add, timeout: calls.append(timeout) or add("probe.run", "ok", "Observed test read."),
    )
    assert doctor.main(["--json"]) == 0
    assert checks(json.loads(capsys.readouterr().out))["probe.run"]["status"] == "skipped"
    assert not calls
    assert (
        doctor.main(["--probe", "--trace", journal(tmp_path, "missing-sandbox-strace"), "--timeout", "12", "--json"])
        == 0
    )
    report = json.loads(capsys.readouterr().out)
    assert calls == [12]
    assert checks(report)["probe.run"]["status"] == "ok"
    assert checks(report)["trace.missing-sandbox-strace"]["status"] == "blocked"


def test_installed_log_stdin():
    result = subprocess.run(
        ["bst-doctor", "--offline", "--log", "-", "--json"],
        input="bwrap: Creating new namespace failed: SECRET\n",
        capture_output=True,
        timeout=10,
        text=True,
        check=True,
    )
    assert "SECRET" not in result.stdout + result.stderr
    assert "log.namespace" in checks(json.loads(result.stdout))


def test_staging_in_another_attempt_cannot_explain_legacy_gap(tmp_path, capsys):
    path = Path(journal(tmp_path, "missing-strace-or-bind-mount"))
    rows = [json.loads(line) for line in path.read_bytes().splitlines()]
    other = [dict(row, attempt=2) for row in (rows[1], rows[2], rows[-3])]
    other[1]["paths"] = ["/usr/bin/strace"]
    path.write_bytes(b"".join(map(encode, rows[:-2] + other + rows[-2:])))
    assert doctor.main(["--offline", "--trace", str(path), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["journal"]["staged_strace_attempts"] == 1
    assert checks(report)["trace.stage"]["status"] == "unknown"


def test_log_chunk_boundary_and_byte_limit(tmp_path, capsys):
    path = tmp_path / "log"
    path.write_bytes(b"x" * 65530 + b"bind mount failed: PRIVATE")
    args = ["--offline", "--log", str(path), "--json"]
    assert doctor.main(args) == 0
    report = json.loads(capsys.readouterr().out)
    assert "log.mount" in checks(report)
    assert doctor.main([*args, "--max-bytes", "64"]) == 2
    assert "log.input" in checks(json.loads(capsys.readouterr().out))


def test_private_tracer_report(tmp_path, capsys):
    rows = [json.loads(line) for line in (DATA / "trace.jsonl").read_bytes().splitlines()]
    rows[4]["tracer"] = "bundled"
    path = tmp_path / "PRIVATE.jsonl"
    path.write_bytes(b"".join(map(encode, rows)))
    assert doctor.main(["--offline", "--trace", str(path), "--json", "--check"]) == 0
    report = json.loads(capsys.readouterr().out)
    check("bst-doctor", report)
    assert checks(report)["trace.bundled-action"]["status"] == "ok"
    assert "trace.host-strace" not in checks(report)

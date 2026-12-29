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
"""Exercise the scheduler guard and evidence boundary without changing host policy."""

import io
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from bst_tools.core.process import Execution
from bst_tools.tree import doctor, doctor_probe, trace, trace_backend, trace_cli, usage
from .test_contracts import check

DATA = Path(__file__).parent / "contracts"


def rows():
    return [json.loads(line) for line in (DATA / "trace.jsonl").read_bytes().splitlines()]


@pytest.mark.parametrize("value,expected", [(b"0", 0), (b"1\n", 1), (b"2", 2), (b"3", 3), (b"4", None), (b"?", None)])
def test_scope(monkeypatch, value, expected):
    monkeypatch.setattr(Path, "read_bytes", lambda self: value)
    assert doctor_probe.yama_scope() == expected


def test_fixture_log_has_tracer_error_missing_from_summary(tmp_path):
    directory = tmp_path / "cache/buildstream/logs/doctor/probe"
    directory.mkdir(parents=True)
    (directory / "build.log").write_bytes(b"PRIVATE strace: ptrace(PTRACE_TRACEME): Operation not permitted")
    (tmp_path / "other.log").write_bytes(b"bwrap: namespace denied")
    assert doctor_probe._failure_markers(tmp_path, Execution(1, stderr="Build failed")) == ["ptrace"]


def test_missing_scope(monkeypatch):
    def denied(self):
        raise PermissionError()

    monkeypatch.setattr(Path, "read_bytes", denied)
    assert doctor_probe.yama_scope() is None


@pytest.mark.parametrize(
    "scope,markers,expected",
    [
        (1, [], "host"),
        (None, ["shell-absent", "child-absent"], "host"),
        (2, ["shell-absent", "child-absent"], "unverified"),
        (2, ["shell-absent", "tracer-present"], "unverified"),
        (2, ["shell-absent", "child-absent", "tracer-present"], "host"),
        (2, ["shell-absent", "child-present", "tracer-present"], "privileged"),
        (1, ["shell-present"], "privileged"),
    ],
)
def test_probe_witness(monkeypatch, scope, markers, expected):
    def invoke(args, *, cwd, env, **kwargs):
        assert "run_probe" in args[2] and env["HOME"] == str(cwd)
        data = rows()
        data[0]["observer"] = "file-access"
        data[1]["element"] = "probe.bst"
        paths = ["/usr/share/" + name for name in ["doctor.txt", *markers]]
        data[2].update(provider="tools.bst", paths=paths)
        data[4]["tracer"] = "host"
        data[5:6] = [dict(data[5], path=path, operation="read") for path in paths]
        (cwd / "run.jsonl").write_bytes(b"".join(map(trace.encode, data)))
        return Execution(0)

    monkeypatch.setattr(doctor_probe, "yama_scope", lambda: scope)
    monkeypatch.setattr(doctor_probe, "_stage", lambda *args: None)
    monkeypatch.setattr(doctor_probe, "CommandRunner", lambda: invoke)
    checks = []
    assert doctor_probe.probe(lambda *args: checks.append(args), 1) == expected
    assert checks[-1][:2] == ("probe.run", "ok" if expected == "host" else "blocked")


@pytest.mark.parametrize("kind", ["timeout", "ptrace", "unverified"])
def test_blocked_cli_never_schedules(monkeypatch, tmp_path, capsys, kind):
    def invoke(*args, **kwargs):
        detail = "strace: ptrace(PTRACE_TRACEME): Operation not permitted" if kind == "ptrace" else "EPERM"
        return Execution(1, stderr="PRIVATE " + detail, timed_out=kind == "timeout")

    monkeypatch.setattr(doctor_probe, "_stage", lambda *args: None)
    monkeypatch.setattr(doctor_probe, "CommandRunner", lambda: invoke)
    monkeypatch.setattr(doctor_probe, "yama_scope", lambda: 2)
    monkeypatch.setattr(trace_cli, "version", lambda _: trace.LIVE_BST_VERSION)

    class Worker:
        def __init__(self, args, *, pass_fds, stdout):
            self.fd = pass_fds[0]

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def wait(self):
            with os.fdopen(os.dup(self.fd), "wb") as stream:
                journal = trace.Journal(stream, 0)
                with pytest.raises(SystemExit) as abort:
                    trace_backend.preflight(journal, None)
                journal.finish()
                return abort.value.code

    monkeypatch.setattr(subprocess, "Popen", Worker)
    path = tmp_path / "trace"
    assert trace_cli.main(["--file-access", "--json", "-o", str(path), "app.bst"]) == 1
    output = capsys.readouterr()
    assert output.err.count("bst-doctor --probe") == 1 and "PRIVATE" not in output.err
    assert b"PRIVATE" not in path.read_bytes()
    report = json.loads(output.out)
    check("bst-trace", report)
    assert report["preflight"] == {"result": kind, "scope": 2}
    assert report["attempts"] == [] and report["dropped"] == 0
    assert trace_cli.main(["--replay", str(path)]) == 0
    assert "Coverage unknown" in capsys.readouterr().out
    review = usage.analyze(io.BytesIO(path.read_bytes()), only_unobserved=True)
    check("bst-usage", review)
    assert review["attempts"] == []
    assert doctor.main(["--offline", "--trace", str(path), "--check", "--json"]) == 1
    result = json.loads(capsys.readouterr().out)
    check("bst-doctor", result)
    assert [c["id"] for c in result["checks"]] == ["trace.preflight"]


@pytest.mark.parametrize("remote", [SimpleNamespace(exec_spec=True), SimpleNamespace(exec_spec=None, action_spec=True)])
def test_remote_skips_probe(monkeypatch, remote):
    monkeypatch.setattr(doctor_probe, "probe", lambda *a: pytest.fail("local probe"))
    journal = trace.Journal(io.BytesIO(), 0)
    trace_backend.preflight(journal, remote)
    assert journal.preflight is None


@pytest.mark.parametrize("result,scope", [("ptrace", 2), ("host", False), ("host", 4), ("PRIVATE", 1)])
def test_untrusted_or_contradictory_stats(result, scope):
    data = rows()
    data[-2]["preflight"] = dict(result=result, scope=scope)
    with pytest.raises(ValueError):
        trace.replay(io.BytesIO(b"".join(map(trace.encode, data))))


def test_real_queue_boundary_in_disposable_interpreter():
    pytest.importorskip("buildstream")
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
import io
from types import SimpleNamespace
from buildstream._stream import Stream
from buildstream._scheduler.queues.buildqueue import BuildQueue
from bst_tools.tree import trace_backend, doctor_probe, trace

seen = []
queue = object.__new__(BuildQueue)
stream = SimpleNamespace(queues=[queue], _context=SimpleNamespace(remote_execution_specs=None))
Stream._enqueue_plan = lambda self, plan: seen.append(plan)
writer = trace.Journal(io.BytesIO(), 0)
trace_backend.install(writer, True)
doctor_probe.probe = lambda *args: 'ptrace'
try:
    Stream._enqueue_plan(stream, 'denied')
except SystemExit as error:
    assert error.code != 0
assert not seen and writer.preflight['result'] == 'ptrace'
doctor_probe.probe = lambda *args: 'bundled'
Stream._enqueue_plan(stream, 'allowed')
assert seen == ['allowed']
""",
        ],
        check=True,
        timeout=15,
    )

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
"""Trace v1, coverage boundaries, redaction and replay without BuildStream."""

import io
import json
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from bst_tools.tree.model import read_snapshot
from bst_tools.tree.trace import LIVE_BST_VERSION, Journal, encode, replay
from bst_tools.tree.trace_backend import Attempt, channel, observation
from bst_tools.tree.trace_cli import main

DATA = Path(__file__).parent / "contracts"
RAW = (DATA / "trace.jsonl").read_bytes()
RECORDS = [json.loads(line) for line in RAW.splitlines()]


def read(rows, **kwargs):
    return replay(io.BytesIO(b"".join(map(encode, rows))), **kwargs)


def call(path, *, op="openat", result=3):
    quoted = "".join(f"\\x{n:02x}" for n in path.encode())
    before = "AT_FDCWD, " if op == "openat" else ""
    return f'[pid   42] {op}({before}"{quoted}", ["SECRET"], 0x123) = {result}\n'.encode()


def test_reader_filters_raw_arguments_and_scopes_actions():
    stream = io.BytesIO()
    journal = Journal(stream, 1 << 20)
    attempt = Attempt(journal, 1)
    attempt.stage("cc.bst", "demo/cc/key", "/usr", ["bin/cc", "include/header.h"])
    for index in (1, 2):
        with channel(attempt), attempt.pipe[0].open("wb") as writer:
            attempt.action = index
            writer.write(call("/usr/bin/cc", op="execve", result=0) * 2)
            writer.write(call("/usr/include/header.h"))
            writer.write(call("/usr/bin/cc", result=-1))
            writer.write(call("/host/home/user"))
            writer.write(call("../PRIVATE"))
            writer.write(b'read(7</usr/include/header.h>, "", 5) = 0\n')
            writer.write(b"--- SIGCHLD {PRIVATE} ---\n")
            writer.write(b"X" * 200000 + b"\n")
            writer.write(b"partial SECRET")
    data = stream.getvalue()
    assert b"SECRET" not in data and b"host/home" not in data and b"PRIVATE" not in data
    rows = [json.loads(line) for line in data.splitlines()]
    assert [(r["action"], r["operation"]) for r in rows if r["kind"] == "input"] == [
        (1, "execve"),
        (1, "openat"),
        (2, "execve"),
        (2, "openat"),
    ]
    summaries = [r for r in rows if r["kind"] == "syscall-summary"]
    assert [r["action"] for r in summaries] == [1, 2]
    for summary in summaries:
        assert summary["counts"] == {
            "relative-path": 1, "failed-call": 1, "zero-byte-read": 1, "non-event": 1, "truncated-record": 2
        }


def test_observation():
    assert observation(call("/usr/a b")) == ("openat", "/usr/a b")
    assert observation(call("/usr/a", result=-1)) is None
    assert observation(call("/host/../outside")) is None
    assert observation(b'openat(AT_FDCWD, "unescaped", 0) = 2') is None
    assert observation(call("relative.h")) is None


def test_retries_and_overlaps_do_not_inherit_ownership():
    start, attempt, stage, _request, action, access, finish, stats, end = RECORDS
    events = [start, attempt, stage, action, access, dict(finish, status="failed")]
    events.extend(
        dict(r, attempt=2) for r in (attempt, stage, dict(stage, provider="other.bst"), action, access, finish)
    )
    events.extend([dict(attempt, attempt=3, status="pulled"), stats, end])
    failed, retried, pulled = read(events)["attempts"]
    assert failed["status"] == "failed" and failed["inputs"][0]["provider"] == "lib.bst"
    assert retried["inputs"][0]["provider"] is None and retried["inputs"][0]["artifact"] is None
    assert pulled["coverage"] == "unknown" and not pulled["inputs"]


def test_parallel_attempts_are_isolated():
    stream = io.BytesIO(encode(RECORDS[0]))
    stream.seek(0, 2)
    journal = Journal(stream, 1 << 20)

    def simulate(index):
        for row in RECORDS[1:-2]:
            event = dict(row, attempt=index)
            if row["kind"] == "stage":
                event["provider"] = f"{index}.bst"
            journal.emit(**event)

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(simulate, range(64)))
    journal.finish()
    stream.write(encode(RECORDS[-1]))
    stream.seek(0)
    report = replay(stream)
    assert len(report["attempts"]) == 64
    for attempt in report["attempts"]:
        assert attempt["inputs"][0]["provider"] == f"{attempt['attempt']}.bst"


def test_loss_is_visible_and_a_valid_prefix_is_preserved():
    stream = io.BytesIO()
    record = RECORDS[1]
    journal = Journal(stream, len(encode(record)))
    assert journal.emit(**record)
    assert not journal.emit(**RECORDS[2])
    assert not journal.emit(**RECORDS[3])
    journal.finish()
    report = replay(io.BytesIO(encode(RECORDS[0]) + stream.getvalue() + encode(RECORDS[-1])))
    assert report["dropped"] == 2
    assert report["attempts"][0]["status"] == "unfinished"
    assert "event-loss" in report["attempts"][0]["gaps"]


def test_interrupted_and_unobserved_runs():
    report = read(RECORDS[:2] + [dict(RECORDS[-1], exit_code=130)])
    assert report["exit_code"] == 130 and report["dropped"] is None
    assert report["attempts"][0]["coverage"] == "unknown"
    for mode in ("remote", "unavailable", "hooks"):
        rows = [*RECORDS[:4], dict(RECORDS[4], mode=mode), *RECORDS[6:]]
        item = read(rows)["attempts"][0]
        assert item["gaps"] == [mode] and not item["inputs"]
        with pytest.raises(ValueError):
            read([*rows[:5], RECORDS[5], *rows[5:]])


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"null\n",
        b"{}\n",
        b"\xff\n",
        RAW[:-45],
        RAW + RAW,
        RAW.replace(b'"format_version":1', b'"format_version":true'),
        RAW.replace(b'"kind":"stage"', b'"kind":"invalid"'),
        RAW.replace(b'"action":1', b'"action":0'),
        RAW.replace(b'"kind":"stage"', b'"kind":"finish"'),
        RAW.replace(b"/usr/include/lib.h", b"/usr/../lib.h"),
        RAW.replace(b'"dropped":0', b'"dropped":-1'),
        b"x" * 65537,
    ],
)
def test_bad_stream(data):
    with pytest.raises(ValueError):
        replay(io.BytesIO(data))


def test_replay_checks_limit_keys_and_options(tmp_path, capsys):
    trace = str(DATA / "trace.jsonl")
    args = ["--replay", trace]
    for extra in (["--max-bytes", "12"], ["--element", "other.bst"], ["--syscalls"], ["-C", "."], ["x.bst"]):
        assert main(args + extra) == 2
        assert not capsys.readouterr().out
    graph = read_snapshot(DATA / "after.json")
    graph.nodes["lib.bst"]["key"] = None
    with pytest.raises(ValueError, match="lib.bst"):
        read(RECORDS, graph=graph)
    graph.nodes["app.bst"]["key"] = "b" * 64
    with pytest.raises(ValueError, match="mismatched"):
        read(RECORDS, graph=graph)
    result = subprocess.run(
        ["bst-trace", "--replay", "-", "--element", "app.bst"], input=RAW, capture_output=True, check=True, timeout=10
    )
    assert b"lib.bst" in result.stdout
    output = tmp_path / "existing"
    output.write_bytes(b"keep")
    assert main(["-o", str(output), "app.bst"]) == 2
    assert output.read_bytes() == b"keep"


def test_previous_version_is_replay_only(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("bst_tools.tree.trace_cli.version", lambda _: "2.8.0")
    output = tmp_path / "live.jsonl"
    assert main(["app.bst", "-o", str(output)]) == 2
    assert LIVE_BST_VERSION in capsys.readouterr().err and not output.exists()
    assert main(["--replay", str(DATA / "trace.jsonl"), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["bst_version"] == "2.8.0"


def test_cli_preserves_exit_code_and_does_not_store_arguments(monkeypatch, tmp_path, capsys):
    class Worker:
        def __init__(self, argv, *, pass_fds, stdout):
            assert argv[-3:] == ["build", "--", "app.bst"]
            assert "PRIVATE" in argv
            os.write(pass_fds[0], encode(RECORDS[-2]))

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            pass

        def wait(self):
            return 17

    monkeypatch.setattr("bst_tools.tree.trace_cli.version", lambda _: LIVE_BST_VERSION)
    monkeypatch.setattr(subprocess, "Popen", Worker)
    path = tmp_path / "failed.jsonl"
    assert main(["app.bst", "--option", "option", "PRIVATE", "-o", str(path), "--format", "json"]) == 17
    assert json.loads(capsys.readouterr().out)["exit_code"] == 17
    assert b"PRIVATE" not in path.read_bytes() and not path.stat().st_mode & 0o077


def test_interrupt_keeps_closed_report(tmp_path, monkeypatch, capsys):
    class Interrupted:
        def __init__(self, *args, **kwargs):
            self.signaled = False

        def __enter__(self):
            return self

        def __exit__(self, *args):
            assert self.signaled

        def poll(self):
            return None

        def wait(self, timeout=None):
            if timeout is None:
                raise KeyboardInterrupt
            return -2

        def send_signal(self, sig):
            self.signaled = True

    monkeypatch.setattr("bst_tools.tree.trace_cli.version", lambda _: LIVE_BST_VERSION)
    monkeypatch.setattr(subprocess, "Popen", Interrupted)
    output = tmp_path / "interrupted.jsonl"
    assert main(["app.bst", "-o", str(output)]) == 130
    assert "unknown" in capsys.readouterr().out
    result = replay(io.BytesIO(output.read_bytes()))
    assert result["exit_code"] == 130 and result["dropped"] is None


def test_file_access_observations_require_positive_results():
    assert observation(b'1234 read(3</usr/include/lib.h>, ""..., 512) = 5') == ("read", "/usr/include/lib.h")
    assert observation(rb'pread64(4<\x2f\x61>, ""..., 4, 0) = 4') == ("pread64", "/a")
    assert observation(b'read(3</usr/file>, "", 5) = 0') is None
    assert observation(b'read(3<pipe:[10]>, ""..., 5) = 2') is None
    assert observation(call("/usr/lib").rstrip() + b"</usr/lib>") == ("openat", "/usr/lib")
    assert observation(call("/usr/lib", op="access", result=0)) == ("access", "/usr/lib")
    assert observation(call("/usr/lib", op="access", result=-1)) is None
    assert observation(rb'newfstatat(AT_FDCWD, "\x2f\x61", {st_mode=0}, 0) = 0') == ("newfstatat", "/a")

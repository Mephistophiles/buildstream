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
"""Host fallback must be private to a single local trace action."""

import io
import json
from pathlib import Path
import subprocess

import pytest

from bst_tools.tree import trace_backend, trace_host
from bst_tools.tree.trace import Journal
from bst_tools.tree.trace_backend import Attempt, channel
from bst_tools.tree.trace_cli import main
from .test_trace import RECORDS, read


def test_runtime_names():
    loader, libs = trace_host.runtime_files("""
    linux-vdso.so.1 (0x0000)
    libunwind.so.8 => /lib/libunwind-8.so (0x0001)
    /lib64/ld-linux-x86-64.so.2 (0x0002)
    """)
    assert libs[loader] == "/lib64/ld-linux-x86-64.so.2"
    assert libs["libunwind.so.8"] == "/lib/libunwind-8.so"


@pytest.mark.parametrize("entry", ["lib.so => not found", "../lib => /lib/lib", "events => /lib/lib", "bad"])
def test_bad_host_library(entry):
    with pytest.raises(ValueError):
        trace_host.runtime_files(entry + "\n/lib/ld-linux.so.2 (0x0001)")


def test_system_tool_ignores_path(tmp_path, monkeypatch):
    fake = tmp_path / "strace"
    fake.write_text("exit 1")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    assert trace_host.system_strace() != str(fake)


def test_private_copy_per_action(monkeypatch, tmp_path):
    monkeypatch.setattr(trace_backend, "bundled_strace", lambda: None)
    binary = tmp_path / "strace"
    binary.write_bytes(b"original")
    monkeypatch.setattr(trace_backend, "system_strace", lambda: binary)
    monkeypatch.setattr(trace_host, "_runtime", lambda path: (None, {}))
    attempt = Attempt(Journal(io.BytesIO(), 65536), 1)
    for _ in range(2):
        with channel(attempt, host=True) as pipe:
            assert pipe.tracer == "host"
            assert pipe.output == pipe.target + "/events"
            assert (pipe.source / "events").is_fifo()
            assert pipe.prefix == [pipe.target + "/strace"]
            copy = pipe.source / "strace"
            assert not copy.samefile(binary) and copy.read_bytes() == b"original"
            copy.chmod(0o755)
            copy.write_bytes(b"changed")
        assert not pipe.source.exists() and attempt.pipe is None
    assert binary.read_bytes() == b"original"


@pytest.mark.parametrize("missing", [True, False])
def test_unavailable_system_tool(monkeypatch, missing):
    stream = io.BytesIO()
    attempt = Attempt(Journal(stream, 65536), 1)
    monkeypatch.setattr(trace_backend, "bundled_strace", lambda: None)
    monkeypatch.setattr(trace_backend, "system_strace", lambda: None if missing else "/PRIVATE")

    def fail(*args, **kwargs):
        raise OSError("PRIVATE")

    monkeypatch.setattr(trace_backend, "stage_tracer", fail)
    with channel(attempt, host=True) as pipe:
        assert pipe is None and attempt.pipe is None
    reason = "missing-host-strace" if missing else "host-strace-runtime"
    assert json.loads(stream.getvalue())["reason"] == reason
    assert b"PRIVATE" not in stream.getvalue()


def test_real_loader(tmp_path):
    binary = trace_host.system_strace()
    if not binary or not Path("/usr/bin/ldd").exists():
        pytest.skip("system strace and ldd required")
    args = trace_host.stage_tracer(binary, tmp_path, str(tmp_path))
    result = subprocess.run([*args, "-V"], capture_output=True, check=True, timeout=5, env={"LD_LIBRARY_PATH": "/missing"})
    assert b"strace" in result.stdout
    assert all(not f.is_symlink() for f in tmp_path.iterdir())


def test_tracer_source_and_legacy_actions():
    assert "tracer" not in read(RECORDS)["attempts"][0]["actions"][0]
    for source in ("host", "sandbox", "bundled"):
        rows = [*RECORDS[:4], dict(RECORDS[4], tracer=source), *RECORDS[5:]]
        assert read(rows)["attempts"][0]["actions"][0]["tracer"] == source
    with pytest.raises(ValueError):
        read([*RECORDS[:4], dict(RECORDS[4], tracer="/PRIVATE"), *RECORDS[5:]])


def test_opt_out_only_for_live_observers(tmp_path):
    assert main(["--replay", "-", "--no-host-strace"]) == 2
    assert main(["--no-host-strace", "-o", str(tmp_path / "run"), "app.bst"]) == 2
    assert not (tmp_path / "run").exists()


def test_private_wheel_before_system_without_ldd(monkeypatch, tmp_path):
    binary = tmp_path / "strace"
    binary.write_bytes(b"bundled")
    monkeypatch.setattr(trace_backend, "bundled_strace", lambda: binary)
    monkeypatch.setattr(trace_backend, "system_strace", lambda: pytest.fail("unexpected system lookup"))
    monkeypatch.setattr(trace_host, "_runtime", lambda *a: pytest.fail("unexpected ldd"))
    attempt = Attempt(Journal(io.BytesIO(), 65536), 1)
    with channel(attempt, host=True) as pipe:
        assert pipe.tracer == "bundled"
        assert pipe.prefix == [pipe.target + "/strace"]
        assert {file.name for file in pipe.source.iterdir()} == {"events", "strace"}
        assert (pipe.source / "strace").read_bytes() == b"bundled"
    with channel(attempt) as pipe:
        assert pipe.tracer == "sandbox" and pipe.source.is_fifo()

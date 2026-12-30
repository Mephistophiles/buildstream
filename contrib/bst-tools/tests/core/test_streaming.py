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
"""Subprocess ownership with real processes and potentially large diagnostics."""

import os
import sys
import tempfile
import threading
import time
import tracemalloc

import pytest

from bst_tools.core.process import DIAGNOSTIC_LIMIT, Cancelled, child, execute, stream_output


def test_stderr_cannot_deadlock_streaming_stdout():
    output = execute([sys.executable, "-c", "import sys; sys.stderr.write('x' * 200000); print('done')"])
    assert output == "done\n"


def test_child_stopped_when_consumer_leaves():
    with child([sys.executable, "-c", "import time; print('ready', flush=True); time.sleep(60)"]) as (process, _):
        assert process.stdout.readline() == "ready\n"
    assert process.poll() is not None
    assert process.stdout.closed


def test_failure_preserves_diagnostics():
    with pytest.raises(ValueError, match="failed fixture"):
        execute([sys.executable, "-c", "import sys; sys.stderr.write('failed fixture'); sys.exit(7)"])


def test_bounded_streaming_diagnostics_and_large_stdout(monkeypatch):
    # Both pipes exceed the kernel buffer. The child allocates the test data.
    size = 4 * 1024 * 1024
    script = f"""
import sys
sys.stderr.buffer.write(b'first' + b'x' * {size} + b'last')
sys.stdout.buffer.write(b'y' * {size})
sys.exit(7)
"""
    monkeypatch.setattr(tempfile, "TemporaryFile", lambda *a, **k: pytest.fail("diagnostics spooled to disk"))
    monkeypatch.setenv("PRIVATE_TEST_ENV", "private-secret")
    count = 0
    tracemalloc.start()
    try:
        with (
            pytest.raises(ValueError) as failure,
            stream_output(
                [sys.executable, "-c", script, "private-arg"], operation="test export", binary=True, timeout=5
            ) as stdout,
        ):
            while chunk := stdout.read(65536):
                count += len(chunk)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert count == size and peak < size // 2
    message = str(failure.value)
    assert message.startswith("test export exited 7: first") and message.endswith("last")
    assert "[stderr truncated]" in message and len(message) < DIAGNOSTIC_LIMIT + 128
    assert "private-secret" not in message and "private-arg" not in message


def test_large_success_preserves_stream_and_does_not_fail_on_noisy_stderr():
    script = "import sys; sys.stderr.buffer.write(b'x'*4194304); sys.stdout.buffer.write(b'abc'*2000000)"
    with stream_output([sys.executable, "-c", script], operation="large export", binary=True, timeout=5) as stdout:
        assert sum(len(part) for part in iter(lambda: stdout.read(65536), b"")) == 6000000


@pytest.mark.parametrize("close", [False, True])
def test_deadline_covers_missing_eof_and_wait_after_eof(close):
    script = "import os,time; " + ("os.close(1); " if close else "") + "time.sleep(10)"
    start = time.monotonic()
    with (
        pytest.raises(ValueError, match="test search timed out"),
        stream_output([sys.executable, "-c", script], operation="test search", timeout=0.25) as stdout,
    ):
        list(stdout)
    assert time.monotonic() - start < 3


@pytest.mark.skipif(os.name != "posix", reason="POSIX session and fork")
def test_deadline_stops_descendant_retaining_pipe_after_leader_exit():
    script = """
import os, time
if os.fork():
    os._exit(0)
print("held", flush=True)
time.sleep(10)
"""
    start = time.monotonic()
    with (
        pytest.raises(ValueError, match="timed out"),
        child([sys.executable, "-c", script], timeout=0.5) as (process, _),
    ):
        assert process.stdout.readline() == "held\n"
        assert process.wait() == 0
        # The grandchild is the only remaining writer. EOF proves that
        # killing the group worked even though its leader was reaped.
        assert process.stdout.read() == ""
    assert time.monotonic() - start < 3
    assert process.stdout.closed and process.stderr.closed


def test_cancel_while_blocked_reaps_process_and_closes_pipes():
    cancel = threading.Event()
    started = time.monotonic()
    script = "import time; print('ready', flush=True); time.sleep(10)"
    with (
        pytest.raises(Cancelled, match="test export cancelled"),
        child([sys.executable, "-c", script], cancelled=cancel, operation="test export") as (process, _),
    ):
        assert process.stdout.readline() == "ready\n"
        cancel.set()
        process.stdout.read()
    assert time.monotonic() - started < 3
    assert process.returncode is not None
    assert process.stdout.closed and process.stderr.closed


def test_interrupted_consumer_does_not_wait_for_producer():
    started = time.monotonic()
    with (
        pytest.raises(KeyboardInterrupt),
        child([sys.executable, "-c", "import time; time.sleep(10)"]) as (process, _),
    ):
        raise KeyboardInterrupt
    assert time.monotonic() - started < 3
    assert process.returncode is not None and process.stdout.closed and process.stderr.closed


def test_deadline_is_not_reset_by_incoming_data():
    script = """
import sys, time
sys.stderr.buffer.write(b'x' * 4194304 + b'last')
sys.stderr.flush()
for _ in range(500):
    print('still active', flush=True)
    time.sleep(.02)
"""
    start = time.monotonic()
    with (
        pytest.raises(ValueError, match="export timed out") as failure,
        stream_output([sys.executable, "-c", script], operation="export", timeout=0.5) as stdout,
    ):
        assert stdout.readline() == "still active\n"
    assert "[stderr truncated]" in str(failure.value) and str(failure.value).endswith("last")
    assert time.monotonic() - start < 3


@pytest.mark.parametrize("extra", [0, 1])
def test_exact_diagnostics_boundary(extra):
    script = f"import sys; sys.stderr.buffer.write(b'x' * {DIAGNOSTIC_LIMIT + extra}); sys.exit(4)"
    with (
        pytest.raises(ValueError, match="export exited 4") as failure,
        stream_output([sys.executable, "-c", script], operation="export"),
    ):
        pass
    detail = str(failure.value).split(": ", 1)[1]
    assert ("[stderr truncated]" in detail) == bool(extra)
    assert detail.count("x") == DIAGNOSTIC_LIMIT

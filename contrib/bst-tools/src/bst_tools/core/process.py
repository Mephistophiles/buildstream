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
"""Bounded analyzer output and cancellable process groups, independent of Textual."""

import io
import math
import os
import signal
import subprocess
import sys
import tarfile
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass

from .cancellation import Cancelled


@dataclass
class Execution:
    returncode: int | None
    stdout: str = ""
    stderr: str = ""
    truncated: bool = False
    timed_out: bool = False


def kill_group(process):
    try:
        if os.name == "posix":
            os.killpg(process.pid, signal.SIGKILL)
        elif process.poll() is None:
            process.kill()
    except ProcessLookupError:
        pass


class CommandRunner:
    """One command at a time; cancellation also stops helpers spawned by analyzers."""

    def __init__(self, cancelled=None):
        self.cancelled = cancelled if cancelled is not None else threading.Event()
        self.lock = threading.Lock()
        self.serial = threading.Lock()
        self.process = None

    def cancel(self):
        self.cancelled.set()
        with self.lock:
            if self.process is not None:
                kill_group(self.process)

    def __call__(self, arguments, *, timeout=120, limit=1024 * 1024, stdout_file=None, cwd=None, env=None):
        with self.serial:
            with self.lock:
                if self.cancelled.is_set():
                    raise Cancelled("Command cancelled")
                process = subprocess.Popen(
                    arguments,
                    cwd=cwd,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=stdout_file if stdout_file is not None else subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    start_new_session=os.name == "posix",
                )
                self.process = process
            buffers = [bytearray(), bytearray()]
            truncated = [False, False]

            def collect(stream, index):
                try:
                    while chunk := stream.read(16384):
                        remaining = max(0, limit - len(buffers[index]))
                        buffers[index].extend(chunk[:remaining])
                        truncated[index] |= len(chunk) > remaining
                finally:
                    stream.close()

            threads = [
                threading.Thread(target=collect, args=(stream, index), daemon=True)
                for index, stream in enumerate((process.stdout, process.stderr))
                if stream is not None
            ]
            for thread in threads:
                thread.start()
            timed_out = False
            try:
                try:
                    process.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    timed_out = True
                    kill_group(process)
                    process.wait()
            finally:
                # A helper retaining a pipe must not outlive its owning command.
                kill_group(process)
                process.wait()
                for thread in threads:
                    thread.join()
                with self.lock:
                    self.process = None
            if self.cancelled.is_set():
                raise Cancelled("Command cancelled")
            return Execution(
                process.returncode, *(b.decode("utf-8", errors="replace") for b in buffers), any(truncated), timed_out
            )


class CliRunner:
    """Bounded text adapter for public bst calls, usable from CLI or TUI."""

    def __init__(self, timeout=120, limit=32 * 1024 * 1024, *, quiet=False):
        self.runner = CommandRunner()
        self.timeout, self.limit = timeout, limit
        self.quiet = quiet
        self.diagnostics = []

    def __call__(self, arguments, **kwargs):
        result = self.runner(arguments, timeout=self.timeout, limit=self.limit, cwd=kwargs.get("cwd"))
        if result.timed_out:
            raise ValueError("BuildStream command timed out")
        if result.truncated:
            raise ValueError(f"BuildStream output exceeded --output-limit ({self.limit} bytes per stream); increase it and retry")
        if result.returncode:
            raise ValueError(result.stderr.strip() or f"{arguments[0]} exited {result.returncode}")
        if result.stderr:
            self.diagnostics.append(result.stderr.strip())
            if not self.quiet:
                print(result.stderr, end="" if result.stderr.endswith("\n") else "\n", file=sys.stderr)
        return subprocess.CompletedProcess(arguments, result.returncode, result.stdout)

    def cancel(self):
        self.runner.cancel()


def execute(arguments):
    return CliRunner(quiet=True)(arguments).stdout


STREAM_TIMEOUT = 120
DIAGNOSTIC_LIMIT = 16 * 1024


class _Diagnostics:
    """Drain the pipe continuously. Keep the start and the last part of long errors."""

    def __init__(self):
        self.head = bytearray()
        self.tail = bytearray()
        self.truncated = False

    def drain(self, stream):
        half = DIAGNOSTIC_LIMIT // 2
        with stream:
            while chunk := stream.read1(16384):
                take = min(half - len(self.head), len(chunk))
                self.head.extend(chunk[:take])
                self.tail.extend(chunk[take:])
                if len(self.tail) > half:
                    self.truncated = True
                    del self.tail[:-half]


def diagnostic_text(diagnostics):
    """Format the bounded excerpt after the drain thread has finished."""
    marker = b"\n[stderr truncated]\n" if diagnostics.truncated else b""
    return (diagnostics.head + marker + diagnostics.tail).decode("utf-8", errors="replace").strip()


@contextmanager
def child(arguments, *, cwd=None, binary=False, timeout=STREAM_TIMEOUT, operation=None, cancelled=None):
    """Own a streaming process until the consumer finishes, times out or leaves early."""
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("Expected a finite positive stream timeout")
    operation = operation or os.path.basename(os.fsdecode(arguments[0]))
    if cancelled is not None and cancelled.is_set():
        raise Cancelled(f"{operation} cancelled")
    deadline = time.monotonic() + timeout
    done = threading.Event()
    diagnostics = _Diagnostics()
    failure = None
    try:
        process = subprocess.Popen(
            arguments,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=os.name == "posix",
        )
    except OSError as exc:
        raise ValueError(f"{operation} failed to start: {exc.strerror}") from exc

    def watch():
        # A blocking read cannot poll a deadline. The group may still hold a
        # pipe after its leader exits, so never use poll() to disarm the timer.
        nonlocal failure
        while not done.is_set():
            remaining = deadline - time.monotonic()
            if cancelled is not None and cancelled.is_set():
                failure = Cancelled(f"{operation} cancelled")
            elif remaining <= 0:
                failure = ValueError(f"{operation} timed out after {timeout:g}s")
            else:
                done.wait(min(remaining, 0.05 if cancelled is not None else threading.TIMEOUT_MAX))
                continue
            kill_group(process)
            return

    reader = threading.Thread(target=diagnostics.drain, args=(process.stderr,), daemon=True)
    guard = threading.Thread(target=watch, daemon=True)
    try:
        if not binary:
            process.stdout = io.TextIOWrapper(process.stdout, encoding="utf-8", errors="strict")
        reader.start()
        guard.start()
        yield process, diagnostics
    finally:
        done.set()
        if guard.ident is not None:
            guard.join()
        # Early closure, interrupts and helpers with inherited descriptors
        # all require group cleanup, even after a successful wait().
        kill_group(process)
        process.wait()
        process.stdout.close()
        if reader.ident is not None:
            reader.join()
        else:
            process.stderr.close()
    if failure is not None:
        detail = diagnostic_text(diagnostics)
        if detail:
            raise type(failure)(f"{failure}: {detail}")
        raise failure


@contextmanager
def stream_output(
    arguments, *, operation, timeout=STREAM_TIMEOUT, cwd=None, binary=False, accepted=(0,), cancelled=None
):
    """Deliver stdout incrementally and check the producer before committing a result."""
    problem = None
    with child(arguments, cwd=cwd, binary=binary, timeout=timeout, operation=operation, cancelled=cancelled) as (
        process,
        diagnostics,
    ):
        try:
            yield process.stdout
        except Cancelled:
            raise
        except (ValueError, tarfile.TarError) as exc:
            # Empty or truncated output may be the first symptom of a tool
            # failure. Let the deadline and stderr take precedence in that case.
            problem = exc
            status = process.poll()
        else:
            # Tar readers stop at an end marker. Drain remaining padding, or
            # discard validation output, without blocking a writer on wait().
            while process.stdout.read(64 * 1024):
                pass
            status = process.wait()
    if problem is not None or status not in accepted:
        if status is not None and status not in accepted:
            reason = f"exited {status}"
        else:
            reason = f"invalid output: {problem}"
        detail = diagnostic_text(diagnostics)
        raise ValueError(f"{operation} {reason}" + (f": {detail}" if detail else "")) from problem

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
"""Private BuildStream 2.8 hooks, installed only in the child running bst build."""

import itertools
import os
import re
import select
import sys
import tempfile
import threading
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
from typing import NamedTuple

from bst_tools.tree import doctor_probe
from bst_tools.tree.syscall_coverage import VERSION
from bst_tools.tree.trace import FILE_OPERATIONS, LIVE_BST_VERSION, Journal, encode, sandbox_path
from bst_tools.tree.trace_host import bundled_strace, stage_tracer, system_strace

# strace -xx encodes every path byte. Parse only the first pathname and result.
_PREFIX = rb"^(?:\[pid\s+\d+\]\s+|\d+\s+)?"
_CALL = re.compile(
    _PREFIX + rb'(execve|openat|access|faccessat|newfstatat|statx)\((?:[^",]+, )?"((?:\\x[0-9a-f]{2})+)"'
)
_READ = re.compile(_PREFIX + rb"(read|pread64)\(\d+<([^>]+)>, ")
_SUCCESS = re.compile(rb" = (\d+)(?:<[^>]*>)?\s*$")
_SYSCALL = re.compile(_PREFIX + rb"([a-z0-9_]+)\(")
_FAILED = re.compile(rb" = -\d+(?:\s|$)")


def classify(line):
    """Return a path witness or a fixed reason. Never retain raw strace text."""
    call = _SYSCALL.match(line)
    if not call:
        return "split-call" if b" resumed>" in line else "non-event"
    if b"<unfinished ...>" in line:
        return "split-call"
    success = _SUCCESS.search(line)
    if not success:
        return "failed-call" if _FAILED.search(line) else "unparsed-call"
    is_read = call[1] in (b"read", b"pread64")
    if is_read:
        if success[1] == b"0":
            return "zero-byte-read"
        match = _READ.match(line)
        if not match:
            return "missing-descriptor"
    else:
        match = _CALL.match(line)
        if not match:
            return "undecodable-path"
        if line.startswith(b"...", match.end()):
            return "truncated-record"
    raw = match[2]
    try:
        if raw.startswith(b"\\x"):
            raw = bytes.fromhex(raw.replace(b"\\x", b"").decode())
        path = raw.decode()
    except ValueError:
        return "undecodable-path"
    if is_read and path.startswith(("pipe:[", "socket:[", "anon_inode:")):
        return "non-file-descriptor"
    if not path.startswith("/"):
        return "relative-path"
    try:
        return match[1].decode(), sandbox_path(path)
    except ValueError:
        return "invalid-path"


def observation(line):
    event = classify(line)
    return event if isinstance(event, tuple) else None


class TraceMount(NamedTuple):
    source: Path
    target: str
    tracer: str
    prefix: list[str]
    output: str


class Attempt:
    def __init__(self, journal, index):
        self.journal = journal
        self.index = index
        self.paths = set()
        self.action = 0
        self.mode = "hooks"
        self.pipe = None

    def emit(self, kind, **fields):
        return self.journal.emit(kind, self.index, **fields)

    def stage(self, provider, artifact, destination, members):
        chunk = []
        for member in members:
            try:
                path = sandbox_path(destination.rstrip("/") + "/" + member.lstrip("/"))
            except ValueError:
                self.emit("gap", reason="invalid-stage-path")
                continue
            chunk.append(path)
            if len(chunk) == 128:
                if self.emit("stage", provider=provider, artifact=artifact, paths=chunk):
                    self.paths.update(chunk)
                chunk = []
        if chunk and self.emit("stage", provider=provider, artifact=artifact, paths=chunk):
            self.paths.update(chunk)


def drain(fd, stop, attempt, action):
    """Bound memory, discard argument strings and keep only staged absolute paths."""
    seen = set()
    buf = b""
    skip = False
    counts = Counter()
    poll = select.poll()
    poll.register(fd, select.POLLIN)
    while True:
        if not poll.poll(50):
            # Check once more after observing completion of the action.
            if stop.is_set() and not poll.poll(0):
                break
            continue
        buf += os.read(fd, 65536)
        *lines, buf = buf.split(b"\n")
        for line in lines:
            if skip:
                skip = False
                continue
            if len(line) > 32768:
                counts["truncated-record"] += 1
                continue
            event = classify(line)
            if isinstance(event, str):
                counts[event] += 1
            elif (
                event[1] in attempt.paths
                and event not in seen
                and attempt.emit("input", action=action, operation=event[0], path=event[1])
            ):
                seen.add(event)
        if skip or len(buf) > 32768:
            if not skip:
                counts["truncated-record"] += 1
            buf = b""
            skip = True
    if attempt.action != action:
        # The runner can fail before creating an action.
        return
    if buf:
        counts["truncated-record"] += 1
    if not seen:
        attempt.emit("gap", reason="no-matched-syscalls")
    attempt.emit("syscall-summary", action=action, counts=dict(counts))


@contextmanager
def channel(attempt, host=False):
    # One private mount per action. Never share writable files between sandboxes.
    with tempfile.TemporaryDirectory(prefix="bst-trace-") as directory:
        root = Path(directory).resolve()
        fifo = root / "events"
        mount = "/tmp/" + root.name
        prefix = ["strace"]
        if host:
            bundled = bundled_strace()
            binary = bundled or system_strace()
            if not binary:
                attempt.emit("gap", reason="missing-host-strace")
                yield None
                return
            try:
                prefix = stage_tracer(binary, root, mount, bundled=bool(bundled))
            except (OSError, ValueError):
                attempt.emit("gap", reason="host-strace-runtime")
                yield None
                return
        try:
            os.mkfifo(fifo, 0o600)
            fd = os.open(fifo, os.O_RDWR | os.O_NONBLOCK)
        except OSError:
            attempt.emit("gap", reason="trace-fifo-failed")
            raise
        stop = threading.Event()
        reader = threading.Thread(target=drain, args=(fd, stop, attempt, attempt.action + 1), daemon=True)
        try:
            reader.start()
            if host:
                attempt.pipe = TraceMount(root, mount, "bundled" if bundled else "host", prefix, mount + "/events")
            else:
                attempt.pipe = TraceMount(fifo, mount, "sandbox", prefix, mount)
            yield attempt.pipe
        finally:
            attempt.pipe = None
            stop.set()
            reader.join()
            os.close(fd)


def observer_gaps(sandbox, env):
    """Report each unmet prerequisite without disclosing the sandbox PATH."""
    if sandbox.re_remote:
        return ["remote-cache"]
    gaps = []
    if "bind-mount" not in sandbox._capabilities:
        gaps.append("missing-bind-mount")
    if not env or not env.get("PATH"):
        gaps.append("sandbox-path-unset")
    elif not sandbox._has_command("strace", env):
        gaps.append("missing-sandbox-strace")
    return gaps


def run_probe():
    """Run only the fixed fixture in a fresh interpreter with the normal hooks."""
    from buildstream._frontend import cli

    with open("run.jsonl", "xb", buffering=0) as stream:
        stream.write(
            encode(
                dict(
                    kind="run",
                    format_version=1,
                    run_id="probe",
                    bst_version=LIVE_BST_VERSION,
                    targets=["probe.bst"],
                    observer="file-access",
                    syscall_coverage_version=VERSION,
                    syscalls=True,
                )
            )
        )
        writer = Journal(stream, 1024 * 1024)
        install(writer, True, True, fixture=True)
        code = 1
        try:
            cli.main(
                args=["--no-colors", "--no-interactive", "--strict", "--error-lines", "80", "build", "--", "probe.bst"],
                prog_name="bst",
            )
            code = 0
        except SystemExit as error:
            # BuildStream reports errors with sys.exit(-1). Match the
            # exit status seen by the parent of a Linux process.
            code = int(error.code or 0) & 0xFF
            raise
        finally:
            writer.finish()
            stream.write(encode({"kind": "end", "exit_code": code}))


def preflight(journal, remote):
    if remote and (remote.exec_spec or remote.action_spec):
        return
    try:
        result = doctor_probe.probe(lambda *args: None, 60)
    except (OSError, ValueError):
        result = None
    journal.preflight = {"result": result or "unverified", "scope": doctor_probe.yama_scope()}
    if result not in ("host", "bundled"):
        # Abort before even cached elements enter the project queues. The
        # parent renders one diagnostic from the closed journal.
        raise SystemExit(1)


def install(journal, syscalls, file_access=False, allow_host=True, *, fixture=False):
    from buildstream import Element
    from buildstream._stream import Stream
    from buildstream._exceptions import CachedFailure, SandboxError
    from buildstream._scheduler.queues import QueueStatus
    from buildstream._scheduler.queues.buildqueue import BuildQueue
    from buildstream._scheduler.queues.pullqueue import PullQueue
    from buildstream.sandbox import Sandbox, SandboxCommandError
    from buildstream.sandbox._sandboxbuildboxrun import SandboxBuildBoxRun
    from buildstream.sandbox._sandboxremote import SandboxRemote

    enqueue = Stream._enqueue_plan

    def enqueue_plan(self, plan, **kwargs):
        # BuildStream has resolved user config and project remote overrides
        # here. Cache-query and fetch-only queues require no local tracing.
        if any(isinstance(q, BuildQueue) for q in self.queues):
            preflight(journal, self._context.remote_execution_specs)
        return enqueue(self, plan, **kwargs)

    assemble = Element._assemble
    assembled = Element._assemble_done
    pending = {}
    stage = Element._stage_artifact
    integrate = Element.integrate
    status = BuildQueue.status
    pull = PullQueue._pull_or_skip
    request = Sandbox.run
    local_run = SandboxBuildBoxRun._run
    create_command = SandboxBuildBoxRun._create_command
    launch = SandboxBuildBoxRun._run_buildbox
    current = threading.local()
    sequence = itertools.count(1)
    skipped = set()

    def files_digest(element):
        proto = element._get_artifact()._get_proto()
        digest = proto.files if proto else None
        return f"{digest.hash}/{digest.size_bytes}" if digest and digest.hash else None

    def begin(element, state):
        name = element._get_full_name()
        index = next(sequence)
        journal.emit(
            "attempt",
            index,
            element=name,
            key=element._get_cache_key(),
            status=state,
            digest=files_digest(element) if state in ("cached", "pulled") else None,
        )
        return Attempt(journal, index)

    def queue_status(self, element):
        result = status(self, element)
        if result == QueueStatus.SKIP and element not in skipped:
            skipped.add(element)
            begin(element, "cached")
        return result

    def pulled(element):
        result = pull(element)
        skipped.add(element)
        begin(element, "pulled")
        return result

    def build(self):
        attempt = current.attempt = begin(self, "started")
        try:
            result = assemble(self)
        except BaseException as error:
            # BuildStream can replay a failed artifact without running any commands.
            # Only record fixed categories. Exception text can contain the shell script.
            if isinstance(error, CachedFailure):
                attempt.emit("gap", reason="cached-failure")
            elif isinstance(error, SandboxCommandError):
                reason = "missing-command" if error.reason == "missing-command" else "sandbox-command-failed"
                attempt.emit("gap", reason=reason)
            attempt.emit("finish", status="failed")
            raise
        else:
            # The scheduler loads the new artifact proto only after the worker
            # returns. Release its staged paths before waiting for that callback.
            pending[self] = attempt.index
            return result
        finally:
            current.attempt = None

    def done(self, successful):
        result = assembled(self, successful)
        index = pending.pop(self, None)
        if index is not None:
            journal.emit(
                "finish",
                index,
                status="success" if successful else "failed",
                digest=files_digest(self) if successful else None,
            )
        return result

    def staged(self, sandbox, **kwargs):
        result = stage(self, sandbox, **kwargs)
        attempt = getattr(current, "attempt", None)
        if attempt:
            attempt.stage(
                self._get_full_name(), self.get_artifact_name(), kwargs.get("path") or "/", result.files_written
            )
        return result

    def integrating(self, sandbox):
        previous = getattr(current, "integration", None)
        current.integration = self._get_full_name()
        try:
            return integrate(self, sandbox)
        finally:
            current.integration = previous

    def requested(self, command, **kwargs):
        attempt = getattr(current, "attempt", None)
        if attempt:
            # Drop labels, shell fragments, host paths and arbitrary arguments.
            executable = os.path.basename(command[0])
            if executable not in ("sh", "bash", "make", "ninja", "cmake", "meson", "clang", "ld.lld"):
                executable = "other"
            attempt.emit("request", executable=executable, integration=getattr(current, "integration", None))
        return request(self, command, **kwargs)

    def local(self, command, *, flags, cwd, env):
        attempt = getattr(current, "attempt", None)
        if not attempt or not syscalls:
            return local_run(self, command, flags=flags, cwd=cwd, env=env)
        gaps = observer_gaps(self, env)
        # Only substitute for a missing tracer. A remote cache, missing
        # bind support or an invalid sandbox PATH requires separate diagnosis.
        host = allow_host and gaps == ["missing-sandbox-strace"]
        if gaps and not host:
            attempt.mode = "unavailable"
            for reason in gaps:
                attempt.emit("gap", reason=reason)
            return local_run(self, command, flags=flags, cwd=cwd, env=env)
        with channel(attempt, host) as pipe:
            if pipe is None:
                attempt.mode = "unavailable"
                attempt.emit("gap", reason="missing-sandbox-strace")
            else:
                attempt.mode = "syscalls"
            return local_run(self, command, flags=flags, cwd=cwd, env=env)

    def traced_command(self, command, *args, **kwargs):
        # SandboxREAPI._run validates the original command in the staged
        # filesystem. A bind-mounted tool only exists at execution time.
        attempt = getattr(current, "attempt", None)
        if attempt and attempt.pipe:
            calls = ["execve", "openat"]
            if file_access:
                calls.extend(FILE_OPERATIONS)
            command = [
                *attempt.pipe.prefix,
                "-f",
                "-z",
                "-qq",
                "-xx",
                "-s",
                "0" if file_access else "1",
                *(["-y"] if file_access else []),
                "-e",
                "trace=" + ",".join(calls),
                "-o",
                attempt.pipe.output,
                "--",
                *command,
            ]
        return create_command(self, command, *args, **kwargs)

    def buildbox(self, argv, *args, **kwargs):
        attempt = getattr(current, "attempt", None)
        if attempt and attempt.pipe:
            argv = [*argv, f"--bind-mount={attempt.pipe.source}:{attempt.pipe.target}"]
            try:
                return launch(self, argv, *args, **kwargs)
            except (SandboxError, OSError):
                # The mount was requested. A runner failure alone cannot prove
                # that the mount (rather than another setup step) failed.
                attempt.emit("gap", reason="buildbox-run-failed")
                raise
        return launch(self, argv, *args, **kwargs)

    def wrap_execute(execute, remote):
        def execute_action(self, action, flags):
            attempt = getattr(current, "attempt", None)
            if attempt:
                attempt.action += 1
                attempt.emit(
                    "action",
                    action=attempt.action,
                    mode="remote" if remote else attempt.mode,
                    command_digest=action.command_digest.hash,
                    **({"tracer": attempt.pipe.tracer} if attempt.pipe and not remote else {}),
                )
            return execute(self, action, flags)

        return execute_action

    if syscalls and not fixture:
        Stream._enqueue_plan = enqueue_plan
    Element._assemble = build
    Element._assemble_done = done
    Element._stage_artifact = staged
    Element.integrate = integrating
    BuildQueue.status = queue_status
    PullQueue._pull_or_skip = staticmethod(pulled)
    Sandbox.run = requested
    SandboxBuildBoxRun._run = local
    SandboxBuildBoxRun._create_command = traced_command
    SandboxBuildBoxRun._run_buildbox = buildbox
    for backend in (SandboxBuildBoxRun, SandboxRemote):
        backend._execute_action = wrap_execute(backend._execute_action, backend is SandboxRemote)


if __name__ == "__main__":
    from buildstream._frontend import cli

    with os.fdopen(int(sys.argv[1]), "wb", buffering=0) as stream:
        writer = Journal(stream, int(sys.argv[2]))
        install(writer, sys.argv[3] != "hooks", sys.argv[3] == "file-access", sys.argv[4] == "auto")
        try:
            cli.main(args=sys.argv[5:], prog_name="bst")
        finally:
            writer.finish()

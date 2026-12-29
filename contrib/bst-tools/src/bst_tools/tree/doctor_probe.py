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
"""Local BuildStream checks and a disposable file-access experiment."""

import os
from pathlib import Path
import re
import shutil
import site
import sys
import tempfile

from bst_tools.core.process import CommandRunner

from .doctor_trace import GAPS, classify, log_checks
from .trace import replay


def runner_info():
    """Resolve the same runner as the pinned adapter, in a short-lived child."""
    from buildstream.sandbox._sandboxbuildboxrun import SandboxBuildBoxRun
    from buildstream import utils

    try:
        runner = SandboxBuildBoxRun._SandboxBuildBoxRun__buildbox_run()
    except utils.ProgramNotFoundError:
        print("missing")
        return
    print("path" if shutil.which("buildbox-run") else "bundled")
    print(os.path.abspath(runner))


def yama_scope():
    try:
        value = Path("/proc/sys/kernel/yama/ptrace_scope").read_bytes().strip()
    except OSError:
        return None
    return int(value) if value in (b"0", b"1", b"2", b"3") else None


def capabilities(add, versions, timeout):
    run = CommandRunner()
    try:
        result = run(
            [
                sys.executable,
                "-c",
                "from bst_tools.tree.trace_backend import install; install(None, True, True); "
                "from bst_tools.tree.doctor_probe import runner_info; runner_info()",
            ],
            timeout=timeout,
            limit=8192,
            cwd=sys.prefix,
        )
        lines = result.stdout.splitlines()
        if result.timed_out:
            add(
                "trace.adapter",
                "blocked",
                "Trace hook loading timed out.",
                "Check the Python environment and local process limits.",
            )
            return False
        if result.returncode or result.truncated or len(lines) not in (1, 2):
            add(
                "trace.adapter",
                "blocked",
                "The BuildStream trace hooks could not be loaded.",
                "Check the pinned BuildStream package and its dependencies in the bst-tools environment.",
            )
            return False
        add("trace.adapter", "ok", "BuildStream trace hooks loaded in the current Python environment.")
        if lines == ["missing"]:
            add(
                "trace.runner",
                "blocked",
                "BuildStream cannot find buildbox-run.",
                "Install a compatible local runner or use the BuildStream wheel with bundled BuildBox.",
            )
            return False
        if len(lines) != 2 or lines[0] not in ("path", "bundled") or not os.path.isabs(lines[1]):
            raise ValueError("Invalid probe result")
        source, runner = lines
        result = run([runner, "--capabilities"], timeout=timeout, limit=65536)
        if result.timed_out or result.returncode or result.truncated:
            add(
                "trace.runner",
                "blocked",
                "The selected buildbox-run --capabilities failed or timed out.",
                "Check the runner installation, execution permissions and runtime libraries.",
            )
            return False
        caps = set(result.stdout.splitlines()) | set(result.stderr.splitlines())
        add(
            "trace.runner",
            "ok",
            "BuildStream selected " + ("buildbox-run on PATH." if source == "path" else "its bundled buildbox-run."),
        )
        info = run([runner, "--version"], timeout=timeout, limit=4096)
        match = re.search(r"\b(\d{1,5}\.\d{1,5}(?:\.\d{1,5})?)\s*$", info.stdout)
        if not info.timed_out and not info.truncated and not info.returncode and match:
            versions["buildbox-run"] = match[1]
        else:
            versions["buildbox-run"] = None
            add("trace.runner-version", "unknown", "Cannot identify the selected buildbox-run version.")
    except (OSError, ValueError):
        add(
            "trace.runner",
            "blocked",
            "The BuildStream runner probe failed.",
            "Check the Python environment and local executable permissions.",
        )
        return False
    if "bind-mount" not in caps:
        add(
            "trace.bind-mount",
            "blocked",
            "The selected buildbox-run does not advertise bind-mount.",
            "Check for an older buildbox-run shadowing the bundled binary on PATH. Select a runner with bind-mount support.",
        )
        return False
    add("trace.bind-mount", "ok", "The selected runner advertises bind-mount. Runtime permission is a separate check.")
    return True


# Only the disposable project executes this script. Signal results with
# reads of staged markers, keeping proc data, PIDs and paths out of reports.
# Bit 19 is the high bit of the fifth hex digit from the right.
_CHECK_CAPS = """\
cap() {
    while read -r key value rest; do
        if [ "$key" = CapEff: ]; then
            case "$value" in
                *[!0-9a-fA-F]*) return ;;
                *[89a-fA-F]????) state=present ;;
                *[0-7]????) state=absent ;;
                *) return ;;
            esac
            read -r marker < "/usr/share/$2-$state"
            return
        fi
    done < "/proc/$1/status"
}
cap self "$1" || :
if [ "$1" = shell ]; then
    while read -r key pid rest; do
        if [ "$key" = TracerPid: ] && [ "$pid" -gt 0 ]; then
            if [ /proc/self/ns/user -ef "/proc/$pid/ns/user" ]; then
                cap "$pid" tracer || :
            fi
            break
        fi
    done < /proc/self/status
    /bin/sh /usr/share/check.sh child || exit 1
    read -r answer < /usr/share/doctor.txt && test "$answer" = ok
fi
"""

ROLES = ("tracer", "shell", "child")


def _capabilities(add, paths):
    states = {}
    for role in ROLES:
        hits = [state for state in ("absent", "present") if f"/usr/share/{role}-{state}" in paths]
        if len(hits) != 1:
            continue
        state = states[role] = hits[0]
        status = "blocked" if role != "tracer" and state == "present" else "ok"
        add(
            f"probe.{role}-cap",
            status,
            f"Effective CAP_SYS_PTRACE {state} for the {role} in the probe shell's user namespace.",
        )
    return states


def _stage(root, env, timeout):
    # Only use host system tools, never executables or sources from a project.
    run = CommandRunner()
    tools = root / "tools"
    for name in ("sh", "mkdir"):
        binary = shutil.which(name, path="/usr/bin:/bin")
        if not binary:
            raise ValueError("missing fixture tool")
        target = tools / "usr/bin" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(binary, target)
        if name == "sh":
            (tools / "bin").mkdir()
            shutil.copy2(binary, tools / "bin/sh")
        libs = run(["/usr/bin/ldd", binary], cwd=root, env=env, timeout=timeout, limit=65536)
        if libs.timed_out or libs.truncated or (libs.returncode and "not a dynamic executable" not in libs.stderr):
            raise ValueError("ldd failed")
        for line in libs.stdout.splitlines():
            parts = line.split()
            if len(parts) >= 3 and parts[1] == "=>":
                dest, source = tools / "usr/lib" / Path(parts[0]).name, parts[2]
            elif parts and parts[0].startswith("/"):
                dest, source = tools / parts[0].lstrip("/"), parts[0]
            else:
                continue
            if not os.path.isabs(source) or ".." in Path(source).parts:
                raise ValueError("missing runtime library")
            dest.parent.mkdir(parents=True, exist_ok=True)
            if not dest.exists():
                shutil.copy2(source, dest)
    (tools / "usr/share").mkdir()
    share = tools / "usr/share"
    (share / "doctor.txt").write_text("ok\n")
    (share / "check.sh").write_text(_CHECK_CAPS)
    for role in ROLES:
        for state in ("absent", "present"):
            (share / f"{role}-{state}").write_text("ok\n")
    (root / "project.conf").write_text("name: doctor\nmin-version: '2.0'\nelement-path: elements\n")
    (root / "elements").mkdir()
    (root / "elements/tools.bst").write_text("kind: import\nsources:\n- kind: local\n  path: tools\n")
    (root / "elements/probe.bst").write_text("""kind: manual
build-depends:
- tools.bst
environment:
  LD_LIBRARY_PATH: /usr/lib
config:
  build-commands:
  - /bin/sh /usr/share/check.sh shell
  strip-commands: []
""")


def _failure_markers(root, result):
    # A frontend summary can omit the worker's stderr. Only inspect logs
    # from our own fresh fixture, never the caller's project or its cache.
    matches = set(classify(result.stderr.encode())) | set(classify(result.stdout.encode()))
    logdir = root / "cache/buildstream/logs/doctor"
    budget = 256 * 1024
    for path in logdir.glob("*/*.log"):
        if not budget:
            break
        try:
            with path.open("rb") as stream:
                block = stream.read(budget)
        except OSError:
            continue
        budget -= len(block)
        matches.update(classify(block))
    return sorted(matches)


def probe(add, timeout):
    """Run the actual trace worker with a private HOME, config, project and cache."""
    with tempfile.TemporaryDirectory(prefix="bst-doctor-") as directory:
        root = Path(directory).resolve()
        env = {
            # Resolve relative PATH entries before changing cwd. BuildStream
            # searches PATH before its bundled BuildBox.
            "PATH": os.pathsep.join(map(os.path.abspath, os.get_exec_path())),
            "HOME": directory,
            "LC_ALL": "C.UTF-8",
            "XDG_CONFIG_HOME": str(root / "config"),
            "XDG_DATA_HOME": str(root / "data"),
            "XDG_CACHE_HOME": str(root / "cache"),
            "TMPDIR": directory,
        }
        if site.ENABLE_USER_SITE:
            env["PYTHONUSERBASE"] = site.getuserbase()
        try:
            _stage(root, env, min(timeout, 5))
        except (OSError, ValueError):
            add(
                "probe.tools",
                "blocked",
                "Cannot stage the disposable project's system tools.",
                "The probe needs sh, mkdir and ldd with their libraries under /usr/bin or /bin.",
            )
            return
        # Call the worker directly. The fixture never enters the project
        # scheduling guard and there is no public bypass switch.
        args = [sys.executable, "-c", "from bst_tools.tree.trace_backend import run_probe; run_probe()"]
        result = CommandRunner()(args, cwd=root, env=env, timeout=timeout, limit=256 * 1024)
        if result.timed_out:
            add(
                "probe.run",
                "blocked",
                "The isolated trace timed out.",
                "Increase --timeout or check local BuildBox startup.",
            )
            return "timeout"
        if result.returncode:
            matches = _failure_markers(root, result)
            log_checks(add, matches, "probe")
            add(
                "probe.run",
                "blocked",
                "The disposable BuildStream build failed.",
                "Check the runner and local sandbox policy. The probe never uses your project's configuration.",
            )
            if "ptrace" in matches:
                return "ptrace"
        try:
            with (root / "run.jsonl").open("rb") as stream:
                report = replay(stream, element="probe.bst")
        except (ValueError, OSError):
            add(
                "probe.evidence",
                "unknown",
                "No complete test attempt was recorded.",
                "Check BuildStream startup, local CAS service and Unix socket support.",
            )
            return
        for row in report["attempts"]:
            for gap in row["gaps"]:
                if gap in (
                    "missing-bind-mount",
                    "missing-sandbox-strace",
                    "missing-host-strace",
                    "host-strace-runtime",
                    "buildbox-run-failed",
                    "trace-fifo-failed",
                    "sandbox-path-unset",
                ):
                    add("probe." + gap, *GAPS[gap])
            if result.returncode or report["exit_code"] or report["dropped"] != 0 or row["status"] != "success":
                continue
            for action in row["actions"]:
                tracer = action.get("tracer")
                reads = {
                    event["path"]
                    for event in row.get("file_events", ())
                    if event["action"] == action["action"]
                    and event["provider"] == "tools.bst"
                    and event["operation"] in ("read", "pread64")
                }
                if tracer in ("bundled", "host") and "/usr/share/doctor.txt" in reads:
                    states = _capabilities(add, reads)
                    add("probe." + tracer, "ok", f"The {tracer} tracer observed the test file read.")
                    if any(states.get(role) == "present" for role in ("shell", "child")):
                        add("probe.run", "blocked", "CAP_SYS_PTRACE reached a build process.")
                        return "privileged"
                    if yama_scope() == 2 and states != {"shell": "absent", "child": "absent", "tracer": "present"}:
                        add("probe.run", "blocked", "Cannot confirm tracer-only CAP_SYS_PTRACE at Yama scope 2.")
                        return "unverified"
                    add(
                        "probe.run",
                        "ok",
                        "A fresh local sandbox delivered a staged file read through the mounted FIFO.",
                    )
                    return tracer
        add(
            "probe.evidence",
            "blocked",
            "The disposable test did not confirm the expected read.",
            "Check strace -y support, bind mounts and sandbox tracing permission.",
        )

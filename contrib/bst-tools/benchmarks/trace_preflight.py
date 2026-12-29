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
"""Run on existing scope 1 and 2 workers. Never write a sysctl or request privileges."""

import ctypes
import errno
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from bst_tools.tree.doctor_probe import _stage, yama_scope
from bst_tools.tree.doctor_trace import classify
from bst_tools.tree.trace import replay


def restrict_child():
    # Only the short-lived test process and its descendants inherit this
    # additional restriction. libseccomp enables no_new_privs before loading.
    lib = ctypes.CDLL("libseccomp.so.2")
    lib.seccomp_init.restype = ctypes.c_void_p
    ctx = ctypes.c_void_p(lib.seccomp_init(0x7FFF0000))  # SCMP_ACT_ALLOW
    syscall = lib.seccomp_syscall_resolve_name(b"ptrace")
    if not ctx or syscall < 0 or lib.seccomp_rule_add(ctx, 0x50000 | errno.EPERM, syscall, 0):
        raise RuntimeError("Cannot create the test restriction")
    if lib.seccomp_load(ctx):
        raise RuntimeError("Cannot apply the test restriction")
    os.execvp(sys.argv[2], sys.argv[2:])


def check(root):
    scope = yama_scope()
    env = dict(
        os.environ,
        HOME=str(root),
        XDG_CONFIG_HOME=str(root / "config"),
        XDG_DATA_HOME=str(root / "data"),
        XDG_CACHE_HOME=str(root / "cache"),
    )
    _stage(root, env, 5)

    def run(*args, restricted=False):
        prefix = [sys.executable, str(Path(__file__).resolve()), "--restrict"] if restricted else []
        proc = subprocess.run(
            [*prefix, *args, "--json"], cwd=root, env=env, timeout=120, capture_output=True, text=True
        )
        assert proc.stdout, proc.stderr
        return proc, json.loads(proc.stdout)

    _, doctor = run("bst-doctor", "--probe")
    checks = {c["id"]: c for c in doctor["checks"]}
    print(
        "Yama scope",
        scope,
        "BuildBox",
        doctor["versions"].get("buildbox-run"),
        [c["detail"] for c in checks.values() if c["id"].endswith("-cap")],
        flush=True,
    )

    def denied(label, restricted):
        path = label + ".jsonl"
        proc, report = run("bst-trace", "--file-access", "-o", path, "probe.bst", restricted=restricted)
        assert proc.returncode and not report["attempts"] and report["dropped"] == 0, report
        expected = "ptrace"
        if restricted:
            # Establish which error this runner actually returns. A denied
            # syscall need not produce a ptrace marker in the task log.
            control = subprocess.run(
                [
                    sys.executable,
                    str(Path(__file__).resolve()),
                    "--restrict",
                    sys.executable,
                    "-c",
                    "from bst_tools.tree.trace_backend import run_probe; run_probe()",
                ],
                env=dict(env, XDG_CACHE_HOME=str(root / "control")),
                cwd=root,
                timeout=90,
                capture_output=True,
                text=True,
            )
            assert control.returncode, "The restricted control unexpectedly succeeded"
            with (root / "run.jsonl").open("rb") as stream:
                failed = replay(stream, element="probe.bst")
            assert failed["exit_code"] == control.returncode
            assert any(a["mode"] == "syscalls" for row in failed["attempts"] for a in row["actions"]), control.stderr
            if "ptrace" not in classify((control.stdout + control.stderr).encode()):
                print("No ptrace marker in the restricted control summary", control.stderr[-1800:], flush=True)
                expected = "unverified"
        assert report["preflight"] == {"result": expected, "scope": scope}, (report, proc.stderr)
        assert proc.stderr.count("bst-doctor --probe") == 1, proc.stderr
        assert run("bst-trace", "--replay", path)[1] == report
        assert not run("bst-usage", path, "--only-unobserved")[1]["attempts"]
        print(label, report["preflight"], "no project attempts", flush=True)

    if scope == 2 and "probe.ptrace" in checks:
        denied("worker-denied", False)
    else:
        assert checks["probe.run"]["status"] == "ok", checks
        for role in ("shell", "child"):
            assert "absent" in checks[f"probe.{role}-cap"]["detail"], checks
        if scope == 2:
            assert "present" in checks["probe.tracer-cap"]["detail"], checks
        proc, report = run("bst-trace", "--file-access", "-o", "live.jsonl", "probe.bst")
        assert proc.returncode == 0 and report["preflight"]["scope"] == scope, (report, proc.stderr)
        assert any(
            e["path"] == "/usr/share/doctor.txt" and e["operation"] == "read"
            for a in report["attempts"]
            for e in a.get("file_events", ())
        ), report
    denied("seccomp-denied", True)
    # A fresh hooks-only build must still work under the same restriction.
    env["XDG_CACHE_HOME"] = str(root / "hooks")
    proc, hooks = run("bst-trace", "-o", "hooks.jsonl", "probe.bst", restricted=True)
    assert proc.returncode == 0 and "preflight" not in hooks and hooks["attempts"], (hooks, proc.stderr)
    assert scope == yama_scope()


if __name__ == "__main__":
    if sys.argv[1:2] == ["--restrict"]:
        restrict_child()
    with tempfile.TemporaryDirectory(prefix="bst-preflight-") as work:
        check(Path(work))

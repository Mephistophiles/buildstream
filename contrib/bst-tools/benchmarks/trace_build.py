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
"""Linux experiment on a generated project. Run with BuildStream 2.8.2."""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path


def observe(events, trace):
    # Private 2.8 hooks live only in this short-lived fixture worker.
    from buildstream import Element
    from buildstream.sandbox import Sandbox
    from buildstream.sandbox._sandboxbuildboxrun import SandboxBuildBoxRun

    assemble = Element._assemble
    stage = Element._stage_artifact
    run = Sandbox.run
    execute = SandboxBuildBoxRun._execute_action
    current = threading.local()
    lock = threading.Lock()

    def record(kind, **fields):
        row = dict(kind=kind, element=current.element, **fields)
        with lock, events.open("a", encoding="utf-8") as output:
            output.write(json.dumps(row, sort_keys=True) + "\n")

    def build(self):
        current.element = self._get_full_name()
        record("assemble")
        return assemble(self)

    def staged(self, sandbox, **kwargs):
        result = stage(self, sandbox, **kwargs)
        record(
            "stage",
            provider=self._get_full_name(),
            artifact=self.get_artifact_name(),
            destination=kwargs.get("path") or "/",
            paths=sorted(result.files_written),
            overwritten=sorted(result.overwritten),
            ignored=sorted(result.ignored),
        )
        return result

    def requested(self, command, **kwargs):
        # Keep only known labels from the fixture, never shell text or environment values.
        label = kwargs.get("label")
        record(
            "request",
            executable="sh" if command[0] == "sh" else "other",
            step=label if label in ("ninja", "true") else "other",
        )
        if trace and label == "ninja":
            # Observe only the generated command inside the sandbox. Tracing
            # the entire client interferes with BuildBox's FUSE stager.
            command = ["sh", "-c", "strace -ff -qq -e trace=execve,openat -o .calls /usr/bin/ninja && cat .calls.*"]
        return run(self, command, **kwargs)

    def action(self, action, flags):
        record("action", command_digest=action.command_digest.hash)
        return execute(self, action, flags)

    Element._assemble = build
    Element._stage_artifact = staged
    Sandbox.run = requested
    SandboxBuildBoxRun._execute_action = action


def worker():
    from buildstream._frontend import cli

    observe(Path(sys.argv[2]), sys.argv[4] == "trace")
    cli.main(args=["--no-colors", "build", sys.argv[3]], prog_name="bst")


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def tools(root):
    # Only use tools installed on the benchmark host, never files from a project.
    for name in ("sh", "make", "ninja", "clang", "ld.lld", "mkdir", "rm", "touch", "cat", "strace"):
        binary = shutil.which(name, path="/usr/bin:/bin")
        if not binary:
            raise RuntimeError(f"Missing fixture tool {name}")
        dest = root / "usr/bin" / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(binary, dest)
        if name == "sh":
            (root / "bin").mkdir(exist_ok=True)
            shutil.copy2(binary, root / "bin/sh")
        libraries = subprocess.check_output(["ldd", binary], text=True)
        # clang and lld are often symlinks into a versioned LLVM prefix.
        # Flatten their libraries by SONAME. Keep the ELF interpreter at its
        # absolute path since it runs before LD_LIBRARY_PATH is consulted.
        for line in libraries.splitlines():
            fields = line.split()
            if "=>" in fields:
                name, path = fields[0], fields[2]
                dest = root / "usr/lib" / name
            elif fields and fields[0].startswith("/"):
                path = fields[0]
                dest = root / path.lstrip("/")
            else:
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            if not dest.exists():
                shutil.copy2(path, dest)


def fixture(project, compile_code):
    write(project / "project.conf", "name: traceprobe\nmin-version: '2.0'\nelement-path: elements\n")
    elements = project / "elements"
    for name in ("used", "unused"):
        write(project / name / f"usr/include/{name}.h", "#define VALUE 42\n")
        write(elements / f"{name}.bst", f"kind: import\nsources:\n- kind: local\n  path: {name}\n")
    deps = "build-depends:\n- used.bst\n- unused.bst\n"
    if not compile_code:
        write(elements / "image.bst", "kind: compose\n" + deps + "config:\n  integrate: false\n")
        return "image.bst"
    tools(project / "tools")
    write(elements / "tools.bst", "kind: import\nsources:\n- kind: local\n  path: tools\n")
    write(project / "src/probe.c", "#include <used.h>\nint answer(void) { return VALUE; }\n")
    write(
        project / "src/build.ninja",
        """rule cc
  command = clang -nostdinc -I/usr/include -MD -MF /buildstream-install/input.d -c $in -o $out
rule link
  command = ld.lld -r -Map=/buildstream-install/link.map $in -o $out
build probe.o: cc probe.c
build /buildstream-install/linked.o: link probe.o
""",
    )
    write(
        elements / "app.bst",
        "kind: manual\n"
        + deps
        + """- tools.bst
environment:
  LD_LIBRARY_PATH: /usr/lib
sources:
- kind: local
  path: src
config:
  build-commands:
  - 'true'
  - ninja
  strip-commands: []
""",
    )
    return "app.bst"


def witnesses(lines):
    # Positive observations only. Keep successful known events, discard all other arguments and paths.
    found = set()
    for line in lines:
        match = re.search(r'\b(execve|openat)\((?:[^",]+, )?"([^"]+)"', line)
        if not match or not re.search(r" = \d+\s*$", line):
            continue
        op, path = match.groups()
        if op == "execve" and path in ("/usr/bin/clang", "/usr/bin/ninja", "/usr/bin/ld.lld"):
            found.add(path)
        if op == "openat" and path in ("/usr/include/used.h", "/usr/include/unused.h"):
            found.add(path)
    return sorted(found)


def attribute(target, rows, paths):
    """Join only unambiguous positive observations in the single-action fixture."""
    stages = [row for row in rows if row["kind"] == "stage" and row["element"] == target]
    result = []
    for path in sorted(set(paths)):
        owners = [
            stage
            for stage in stages
            if any(str(Path("/") / stage["destination"] / member) == path for member in stage["paths"])
        ]
        owner = owners[0] if len(owners) == 1 else None
        result.append(
            {
                "element": target,
                "operation": "execve" if path.startswith("/usr/bin/") else "openat",
                "path": path,
                "provider": owner["provider"] if owner else None,
                "artifact": owner["artifact"] if owner else None,
            }
        )
    return result


def trial(root, target, mode, trace):
    project = root / "project"
    cache = root / ("baseline" if mode == "plain" else "observed")
    env = dict(
        os.environ, XDG_CACHE_HOME=str(cache), XDG_CONFIG_HOME=str(root / "config"), XDG_DATA_HOME=str(root / "data")
    )
    events = root / (mode + ".jsonl")
    events.touch()

    def bst(*args):
        return subprocess.check_output(["bst", "--no-colors", *args], env=env, cwd=project, text=True, timeout=120)

    command = ["bst", "--no-colors", "build", target]
    if mode != "plain":
        command = [
            sys.executable,
            str(Path(__file__).resolve()),
            "--worker",
            str(events),
            target,
            "trace" if trace else "hooks",
        ]
    rss = root / (mode + ".rss")
    if Path("/usr/bin/time").is_file():
        command = ["/usr/bin/time", "-f", "%M", "-o", str(rss), *command]
    start = time.perf_counter()
    subprocess.run(command, env=env, cwd=project, check=True, timeout=180)
    seconds = time.perf_counter() - start
    seen = []
    raw_size = 0
    rows = [json.loads(row) for row in events.read_text().splitlines()]
    if trace and any(row["kind"] == "action" and row["element"] == target for row in rows):
        # A warm run can still read yesterday's artifact log. Only inspect
        # logs for actions that actually ran in this attempt.
        log = bst("artifact", "log", target)
        calls = [line for line in log.splitlines() if re.search(r"\b(execve|openat)\(", line)]
        raw_size = sum(len(line.encode()) + 1 for line in calls)
        seen = witnesses(calls)
    dest = root / mode
    bst("artifact", "checkout", "--deps", "none", "--no-integrate", "--directory", str(dest), target)
    files = {
        str(p.relative_to(dest)): hashlib.sha256(p.read_bytes()).hexdigest() for p in dest.rglob("*") if p.is_file()
    }
    if target == "app.bst":
        depfile = (dest / "input.d").read_text()
        assert "/usr/include/used.h" in depfile and "unused.h" not in depfile
        assert "probe.o" in (dest / "link.map").read_text() and "linked.o" in files
    identity = bst("show", "--deps", "none", "--format", "%{full-key} %{artifact-cas-digest}", target).strip()
    return {
        "mode": mode,
        "identity": identity,
        "files": files,
        "seconds": round(seconds, 3),
        "max_rss_kib": int(rss.read_text().strip()) if rss.exists() else None,
        "coverage": {"plain": "disabled", "cold": "partial", "warm": "unknown"}[mode],
        "reason": {
            "plain": "baseline",
            "cold": "selected syscalls only" if trace else "BuildStream hooks only",
            "warm": "cache hit without execution",
        }[mode],
        "inputs": attribute(target, rows, seen),
        "event_bytes": events.stat().st_size,
        "syscall_bytes": raw_size,
        "observed": sorted(set(seen)),
        "events": rows,
    }


def experiment(compile_code=True, trace=True):
    with tempfile.TemporaryDirectory(prefix="bst-trace-") as tmp:
        root = Path(tmp)
        target = fixture(root / "project", compile_code)
        results = [trial(root, target, mode, trace) for mode in ("plain", "cold", "warm")]
    plain, cold, warm = results
    for result in results:
        print(result["mode"], result["identity"], result["observed"], result["files"], file=sys.stderr)
    assert plain["files"] and plain["files"] == cold["files"] == warm["files"]
    assert re.fullmatch(r"[a-f0-9]{64} [a-f0-9]{64}/[0-9]+", plain["identity"]), plain["identity"]
    assert plain["identity"] == cold["identity"] == warm["identity"]
    assert not warm["events"], warm["events"]
    rows = [row for row in cold["events"] if row["element"] == target]
    staged = {row["provider"]: row["paths"] for row in rows if row["kind"] == "stage"}
    for provider in ("used", "unused"):
        assert f"usr/include/{provider}.h" in staged[provider + ".bst"], staged
    if compile_code:
        assert [row["step"] for row in rows if row["kind"] == "request"] == ["true", "ninja"], rows
        assert sum(row["kind"] == "action" for row in rows) == 1
        if trace:
            assert set(cold["observed"]) == {
                "/usr/bin/clang",
                "/usr/bin/ninja",
                "/usr/bin/ld.lld",
                "/usr/include/used.h",
            }, cold["observed"]
            assert not warm["observed"]
            for item in cold["inputs"]:
                assert item["provider"] == ("used.bst" if item["operation"] == "openat" else "tools.bst"), item
    return results


if __name__ == "__main__":
    if sys.argv[1:2] == ["--worker"]:
        worker()
    else:
        import argparse

        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("--stage-only", action="store_true", help="Compose two artifacts without executing tools")
        parser.add_argument("--no-strace", action="store_true", help="Only record BuildStream hooks")
        args = parser.parse_args()
        print(json.dumps(experiment(not args.stage_only, not (args.no_strace or args.stage_only)), indent=2))

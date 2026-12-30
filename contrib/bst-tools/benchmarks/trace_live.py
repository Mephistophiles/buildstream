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
"""Exercise the installed collector with private caches on the Linux CI runner."""

import json
import os
import shlex
import shutil
import signal
import subprocess
import tempfile
import time
from pathlib import Path

from assembly_live import check_assembly
from trace_build import fixture, write
from trace_preflight import check as check_preflight


def check(root):
    project = root / "project"
    target = fixture(project, True)
    shutil.copy2("/usr/bin/sleep", project / "tools/usr/bin/sleep")
    env = dict(os.environ, XDG_CONFIG_HOME=str(root / "config"), XDG_DATA_HOME=str(root / "data"))

    def run(*args, cache="observed", success=True, capture_errors=False):
        p = subprocess.run(
            args,
            env=dict(env, XDG_CACHE_HOME=str(root / cache)),
            cwd=project,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE if capture_errors else None,
            text=True,
            timeout=180,
            check=False,
        )
        assert (p.returncode == 0) == success, (args, p.returncode, p.stderr)
        return p

    def identity(cache, element=target):
        return run(
            "bst",
            "--no-colors",
            "show",
            "--deps",
            "none",
            "--format",
            "%{full-key} %{artifact-cas-digest}",
            element,
            cache=cache,
        ).stdout.strip()

    def trace(label, element, *options, cache="observed", success=True):
        path = root / (label + ".jsonl")
        p = run("bst-trace", "-o", str(path), "--format", "json", *options, element, cache=cache, success=success)
        report = json.loads(p.stdout)
        assert report["exit_code"] == p.returncode and report["dropped"] == 0, report
        assert report == json.loads(run("bst-trace", "--replay", str(path), "--format", "json").stdout)
        assert b"NO_RAW_ARG" not in path.read_bytes()
        print(label, report, flush=True)
        if label == "cold":
            for name in (target, "parallel.bst"):
                item = next(a for a in report["attempts"] if a["element"] == name)
                assert any(i["provider"] == "used.bst" for i in item["inputs"])
                assert not any(i["provider"] == "unused.bst" for i in item["inputs"])
        return next(a for a in report["attempts"] if a["element"] == element)

    run("bst", "build", target, cache="plain")
    expected = identity("plain")
    write(project / "elements/parallel.bst", (project / "elements" / target).read_text())
    cold = trace("cold", target, "--syscalls", "parallel.bst")
    assert [cold["key"], cold["digest"]] == expected.split(), expected
    assert expected == identity("observed")
    assert len(cold["actions"]) == 1 and cold["requests"] == ["sh", "sh"]
    assert cold["actions"][0]["tracer"] == "sandbox"
    inputs = {(row["operation"], row["path"]): row["provider"] for row in cold["inputs"]}
    assert inputs["openat", "/usr/include/used.h"] == "used.bst"
    for name in ("clang", "ld.lld", "ninja"):
        assert inputs["execve", "/usr/bin/" + name] == "tools.bst"
    assert ("openat", "/usr/include/unused.h") not in inputs
    warm = trace("warm", target, "--syscalls")
    assert warm["status"] == "cached" and warm["coverage"] == "unknown" and not warm["inputs"]
    assert warm["digest"] == cold["digest"]
    hooks = trace("hooks", target, cache="hooks")
    assert hooks["actions"][0]["mode"] == "hooks" and not hooks["inputs"]
    assert expected == identity("hooks")
    log = run("bst", "artifact", "log", target).stdout
    assert "execve(" not in log and "openat(" not in log

    snapshot = root / "graph.json"
    run("bst-snapshot", target, "-o", str(snapshot))
    replay = run(
        "bst-trace",
        "--replay",
        str(root / "cold.jsonl"),
        "--element",
        target,
        "--snapshot",
        str(snapshot),
        "--format",
        "json",
    )
    assert json.loads(replay.stdout)["attempts"] == [cold]

    def usage(label, consumer=target, *options):
        result = run("bst-usage", str(root / (label + ".jsonl")), "--consumer", consumer, "--format", "json", *options)
        rows = json.loads(result.stdout)["attempts"][0]["dependencies"]
        print("usage", label, {row["provider"]: row["status"] for row in rows}, flush=True)
        return {row["provider"]: row for row in rows}

    graph = ("--snapshot", str(snapshot))
    rows = usage("cold", target, *graph)
    assert rows["tools.bst"]["status"] == rows["used.bst"]["status"] == "observed"
    assert rows["unused.bst"]["roles"] == ["build"]
    # Ninja opens build.ninja relative to its working directory. We cannot
    # tell that path apart from a relative access to a staged dependency.
    assert cold["syscall_coverage"]["actions"][0]["counts"]["relative-path"] > 0
    assert rows["unused.bst"]["status"] == "unknown"
    assert "unresolved-syscalls" in rows["unused.bst"]["reasons"]
    assert not usage("cold", target, *graph, "--only-unobserved")
    for label in ("warm", "hooks"):
        rows = usage(label, target, *graph)
        assert len(rows) == 3 and all(row["status"] == "unknown" for row in rows.values())

    def review(command, *labels, consumer=target, options=graph):
        flags = [flag for label in labels for flag in ("--trace", str(root / (label + ".jsonl")))]
        result = run(command, *options, "--suggest-build", consumer, *flags, "--format", "json")
        report = json.loads(result.stdout)
        print(command, labels, report["usage"]["edits"], flush=True)
        return report

    impact = review("bst-impact", "cold")
    optimized = review("bst-optimize", "cold")
    assert impact["usage"] == optimized["usage"]
    assert not impact["usage"]["eligible"] and not impact["removals"]["edges"]
    assert "scenario" not in optimized
    assert "scenario" not in review("bst-optimize", "cold", "warm")
    assert not review("bst-impact", "hooks")["removals"]["edges"]

    # Test the hypothesis only in this generated project, with a fresh cache.
    original = (project / "elements" / target).read_text()
    write(project / "elements/without.bst", original.replace("- unused.bst\n", ""))
    run("bst", "build", "without.bst", cache="without")
    key, digest = identity("without", "without.bst").split()
    assert key != cold["key"] and digest == cold["digest"]
    print("clean rebuild without unused.bst", digest, flush=True)

    # A different source configuration actually opens the other header.
    shutil.copytree(project / "src", project / "variant")
    write(project / "variant/probe.c", (project / "src/probe.c").read_text().replace("<used.h>", "<unused.h>"))
    write(project / "elements/variant.bst", original.replace("path: src", "path: variant"))
    trace("variant", "variant.bst", "--syscalls")
    assert usage("variant", "variant.bst")["unused.bst"]["status"] == "observed"

    # Compare the same consumer across revisions. Only the source and key change.
    baseline = root / "baseline.json"
    write(project / "elements" / target, original.replace("path: src", "path: variant"))
    run("bst-snapshot", target, "-o", str(baseline))
    base = trace("baseline", target, "--syscalls", "parallel.bst", cache="baseline")
    assert base["key"] != cold["key"]
    write(project / "elements" / target, original)
    lint = run(
        "bst-lint",
        *graph,
        "--baseline",
        str(baseline),
        "--trace",
        str(root / "cold.jsonl"),
        "--baseline-trace",
        str(root / "baseline.jsonl"),
        "--format",
        "json",
        "--fail-on",
        "warning",
    )
    report = json.loads(lint.stdout)
    print("trace lint", report, flush=True)
    assert not report["findings"] and not report["baseline"]["resolved"] and not report["failed"]
    evidence = next(row for row in report["usage"] if row["consumer"] == target)
    assert "current-unresolved-syscalls" in evidence["skipped"]

    # An absolute-only control still permits an advisory simulation.
    clean = "absolute.bst"
    command = "  - cat /usr/include/used.h > /buildstream-install/input"
    write(project / "elements" / clean, original.replace("  - ninja", command))
    clean_graph = ("--snapshot", str(root / "absolute.json"))
    run("bst-snapshot", clean, "-o", clean_graph[1])
    absolute = trace("absolute", clean, "--syscalls")
    assert not absolute["gaps"] and not absolute["unresolved"]
    assert list(usage("absolute", clean, *clean_graph, "--only-unobserved")) == ["unused.bst"]
    impact = review("bst-impact", "absolute", consumer=clean, options=clean_graph)
    optimized = review("bst-optimize", "absolute", consumer=clean, options=clean_graph)
    assert impact["usage"] == optimized["usage"]
    assert impact["usage"]["eligible"] == ["unused.bst"]
    assert impact["usage"]["build_inputs"]["removed"] == ["unused.bst"]
    assert impact["removals"]["edges"] == [{"from": clean, "to": "unused.bst", "roles": ["build"]}]
    assert optimized["scenario"]["avoided"]["elements"] == ["unused.bst"]

    # Exercise read, metadata and integration evidence in an isolated element.
    write(
        project / "elements/integration.bst",
        (project / "elements/unused.bst").read_text().replace("path: unused", "path: integration")
        + "public:\n  bst:\n    integration-commands:\n    - 'true'\n",
    )
    write(project / "integration/usr/share/integration", "fixture\n")
    write(
        project / "elements/access.bst",
        original.replace("- tools.bst", "- tools.bst\n- integration.bst").replace(
            "  - ninja", "  - 'test -e /usr/include/unused.h && read -r line < /usr/include/used.h'\n  - ninja"
        ),
    )
    trace("access", "access.bst", "--file-access")
    access = usage("access", "access.bst")
    assert "integration-command" in access["integration.bst"]["reasons"]
    assert "metadata-probe" in access["unused.bst"]["reasons"]
    assert any(e["operation"] in ("read", "pread64") for e in access["used.bst"]["file_events"])

    check_assembly(root, run, trace, identity)

    # Reuse the same cached inputs but give a second consumer a very small journal.
    write(project / "elements/small.bst", (project / "elements" / target).read_text())
    limited = root / "limited.jsonl"
    result = run("bst-trace", "--max-bytes", "1024", "-o", str(limited), "small.bst", "--format", "json")
    assert limited.stat().st_size <= 1024 and json.loads(result.stdout)["dropped"] > 0

    write(
        project / "elements/bad.bst",
        """kind: manual
build-depends:
- tools.bst
config:
  build-commands:
  - 'test NO_RAW_ARG = failure'
  strip-commands: []
""",
    )
    for label, flags in (("bad", []), ("retry", ["--retry-failed"])):
        failed = trace(label, "bad.bst", "--syscalls", *flags, success=False)
        assert failed["status"] == "failed"

    # Compare an actual install failure with and without the observer. An old
    # failure in the artifact cache must not be described as a new make run.
    write(
        project / "elements/docs.bst",
        """kind: manual
build-depends:
- tools.bst
environment:
  LD_LIBRARY_PATH: /usr/lib
sources:
- kind: local
  path: docs
config:
  install-commands:
  - make install docs
  strip-commands: []
""",
    )
    makefile = project / "docs/Makefile"
    install = ".PHONY: install\ninstall:\n\t@/bin/sh -c 'echo installed'\n"
    write(makefile, install)
    run("bst", "--strict", "build", "docs.bst", cache="plain", success=False)
    failed = trace("docs", "docs.bst", "--error-lines", "40", "--hints", "always", success=False)
    assert "sandbox-command-failed" in failed["gaps"]

    # Follow the suggestions against this disposable project and its private caches.
    argv = ("bst-trace", "--replay", str(root / "docs.jsonl"), "--json")
    quiet = run(*argv, "--hints", "never", capture_errors=True)
    guided = run(*argv, "--hints", "always", capture_errors=True)
    assert quiet.stdout == guided.stdout and not quiet.stderr
    assert "sandbox command failed" in guided.stderr, guided.stderr
    log_cmd, inputs_cmd, detail = [shlex.split(line) for line in guided.stderr.splitlines() if line.startswith("    bst")]
    assert log_cmd == ["bst", "--strict", "artifact", "log", "--", "docs.bst"]
    assert inputs_cmd == ["bst-inputs", "--", "docs.bst"]
    assert detail == [*argv[:-1], "--element=docs.bst", "--json"]
    for cache in ("plain", "observed"):
        log = run(*log_cmd, cache=cache).stdout
        assert "No rule to make target" in log and "docs" in log, log[-1000:]
    assert "make install docs" in run(inputs_cmd[0], "--json", *inputs_cmd[1:]).stdout
    assert json.loads(run(*detail).stdout)["attempts"] == [failed]
    cached = trace("docs-cached", "docs.bst", success=False)
    assert "cached-failure" in cached["gaps"] and not cached["actions"]
    retried = trace("docs-retry", "docs.bst", "--retry-failed", "--file-access", success=False)
    assert "sandbox-command-failed" in retried["gaps"] and retried["actions"]
    assert b"make install docs" not in (root / "docs.jsonl").read_bytes()
    write(makefile, install + ".PHONY: docs\ndocs:\n\t@/bin/sh -c 'echo documented'\n")
    assert trace("docs-fixed", "docs.bst", "--file-access")["status"] == "success"

    # Wait for the child inside the actual sandbox before interrupting the CLI.
    bad = (project / "elements/bad.bst").read_text()
    write(project / "elements/wait.bst", bad.replace("test NO_RAW_ARG = failure", "sleep 30"))
    path = root / "interrupted.jsonl"
    with subprocess.Popen(
        ["bst-trace", "--syscalls", "-o", str(path), "wait.bst"],
        cwd=project,
        env=dict(env, XDG_CACHE_HOME=str(root / "observed")),
    ) as process:
        deadline = time.monotonic() + 25
        while not path.exists() or b'"path":"/usr/bin/sleep"' not in path.read_bytes():
            assert process.poll() is None and time.monotonic() < deadline, "Missing sleep witness"
            time.sleep(0.1)
        process.send_signal(signal.SIGINT)
        assert process.wait(timeout=25) == 130
    report = json.loads(run("bst-trace", "--replay", str(path), "--format", "json").stdout)
    assert report["exit_code"] == 130

    # A missing optional tracer must leave the original action runnable.
    (project / "tools/usr/bin/strace").unlink()
    unavailable = trace("unavailable", target, "--syscalls", "--no-host-strace")
    assert unavailable["actions"][0]["mode"] == "unavailable" and not unavailable["inputs"]
    assert "missing-sandbox-strace" in unavailable["gaps"]
    assert "missing-bind-mount" not in unavailable["gaps"]

    # Without any project changes, the default fallback must observe the
    # real compiler and produce the same artifact as the unwrapped build.
    hosted = trace("hosted", target, "--file-access", cache="hosted")
    assert hosted["actions"][0]["tracer"] == "host"
    assert "missing-sandbox-strace" not in hosted["gaps"]
    assert any(i["path"] == "/usr/include/used.h" and i["provider"] == "used.bst" for i in hosted["inputs"])
    assert hosted["staged"] == unavailable["staged"]
    assert identity("hosted") == identity("observed")
    assert b"/tmp/bst-trace-" not in (root / "hosted.jsonl").read_bytes()
    summary = run("bst-doctor", "--offline", "--trace", str(root / "hosted.jsonl"), "--json")
    assert any(c["id"] == "trace.host-strace" for c in json.loads(summary.stdout)["checks"])

    # A healthy local probe and an explicitly disabled fallback can coexist.
    result = run("bst-doctor", "--probe", "--trace", str(root / "unavailable.jsonl"), "--json")
    diagnosis = json.loads(result.stdout)
    checks = {item["id"]: item["status"] for item in diagnosis["checks"]}
    assert checks.get("trace.missing-sandbox-strace") == "blocked", diagnosis
    assert checks.get("trace.bind-mount") == "ok" and checks.get("probe.run") == "ok", diagnosis
    assert target not in result.stdout and str(root) not in result.stdout and "NO_RAW_ARG" not in result.stdout


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="bst-preflight-") as directory:
        check_preflight(Path(directory))
    with tempfile.TemporaryDirectory(prefix="bst-trace-live-") as directory:
        check(Path(directory))

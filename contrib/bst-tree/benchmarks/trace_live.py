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
import subprocess
import tempfile
from pathlib import Path

from trace_build import fixture, write


def check(root):
    project = root / "project"
    target = fixture(project, True)
    env = dict(os.environ, XDG_CONFIG_HOME=str(root / "config"), XDG_DATA_HOME=str(root / "data"))

    def run(*args, cache="observed", success=True):
        p = subprocess.run(
            args,
            env=dict(env, XDG_CACHE_HOME=str(root / cache)),
            cwd=project,
            stdout=subprocess.PIPE,
            text=True,
            timeout=180,
            check=False,
        )
        assert (p.returncode == 0) == success, (args, p.returncode)
        return p

    def identity(cache):
        return run(
            "bst",
            "--no-colors",
            "show",
            "--deps",
            "none",
            "--format",
            "%{full-key} %{artifact-cas-digest}",
            target,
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
        return next(a for a in report["attempts"] if a["element"] == element)

    run("bst", "build", target, cache="plain")
    expected = identity("plain")
    cold = trace("cold", target, "--syscalls")
    assert expected == identity("observed")
    assert len(cold["actions"]) == 1 and cold["requests"] == ["sh", "sh"]
    inputs = {(row["operation"], row["path"]): row["provider"] for row in cold["inputs"]}
    assert inputs["openat", "/usr/include/used.h"] == "used.bst"
    for name in ("clang", "ld.lld", "ninja"):
        assert inputs["execve", "/usr/bin/" + name] == "tools.bst"
    assert ("openat", "/usr/include/unused.h") not in inputs
    warm = trace("warm", target, "--syscalls")
    assert warm["status"] == "cached" and warm["coverage"] == "unknown" and not warm["inputs"]
    hooks = trace("hooks", target, cache="hooks")
    assert hooks["actions"][0]["mode"] == "hooks" and not hooks["inputs"]
    assert expected == identity("hooks")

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


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="bst-trace-live-") as directory:
        check(Path(directory))

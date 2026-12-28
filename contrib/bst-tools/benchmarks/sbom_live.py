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
"""Follow an archive member through a real BuildStream link and an image checkout."""

import hashlib
import json
import os
import subprocess
import tarfile
import tempfile
from pathlib import Path

from trace_build import tools, write


def check(root):
    project = root / "project"
    env = dict(
        os.environ,
        XDG_CONFIG_HOME=str(root / "config"),
        XDG_DATA_HOME=str(root / "data"),
        XDG_CACHE_HOME=str(root / "cache"),
    )

    def run(*args):
        return subprocess.check_output(args, cwd=project, env=env, text=True, timeout=180)

    write(project / "project.conf", "name: provenance\nmin-version: '2.0'\nelement-path: elements\n")
    tools(project / "tools")
    elements = project / "elements"
    for name in ("tools", "codec", "image"):
        write(elements / f"{name}.bst", f"kind: import\nsources:\n- kind: local\n  path: {name}\n")
    for name in ("decode", "discarded", "unused", "missing", "plugin"):
        write(project / f"{name}.c", f"int {name}(void) {{ return 42; }}\n")
        run("clang", "-fPIC", "-ffunction-sections", "-c", f"{name}.c")
    archive = project / "codec/usr/lib/libcodec.a"
    archive.parent.mkdir(parents=True)
    run("ar", "rcs", archive, "decode.o", "discarded.o")
    write(project / "src/media.c", "extern int decode(void); int media(void) { return decode(); }\n")
    write(
        elements / "media.bst",
        """kind: manual
build-depends:
- tools.bst
- codec.bst
environment:
  LD_LIBRARY_PATH: /usr/lib
sources:
- kind: local
  path: src
config:
  build-commands:
  - clang -fPIC -nostdinc -c media.c
  - ld.lld -shared -soname libmedia.so -Map=/buildstream-install/media.map media.o /usr/lib/libcodec.a -o /buildstream-install/libmedia.so
  strip-commands: []
""",
    )
    run("bst-trace", "--syscalls", "-o", "media.jsonl", "media.bst")
    checkout = ("bst", "artifact", "checkout", "--deps", "none", "--no-integrate")
    run(*checkout, "--directory", "linked", "media.bst")
    lib = project / "image/usr/lib"
    lib.mkdir(parents=True)
    (project / "image/usr/bin").mkdir()
    run("strip", "-o", lib / "libmedia.so", "linked/libmedia.so")
    for name in ("unused", "missing", "plugin"):
        run("ld.lld", "-shared", "-soname", f"lib{name}.so", f"{name}.o", "-o", f"lib{name}.so")
    (project / "libplugin.so").rename(lib / "libplugin.so")
    write(project / "player.c", "extern int media(void); int _start(void) { return media(); }\n")
    run("clang", "-c", "player.c")
    run(
        "ld.lld",
        "player.o",
        "linked/libmedia.so",
        "libmissing.so",
        "--as-needed",
        "libunused.so",
        "-o",
        "image/usr/bin/player",
    )
    run("bst", "build", "image.bst")
    run(*checkout, "--tar", "image.tar", "image.bst")
    write(project / "elf.json", run("bst-elf", "--archive", "image.bst", "image.tar", "--json"))
    evidence = (
        "--archive",
        "/usr/lib/libcodec.a",
        archive,
        "--link",
        "linked/libmedia.so",
        "linked/media.map",
        "--transform",
        "strip",
        "linked/libmedia.so",
        lib / "libmedia.so",
        "--trace",
        "media.jsonl",
        "--consumer",
        "media.bst",
        "--format",
        "json",
    )
    flags = ("bst-sbom", "--image", "image.tar", "--elf", "elf.json", *evidence)
    direct = ("bst-sbom", "--image", "image.tar", "--analyze-elf", *evidence)
    sha = hashlib.sha256(archive.read_bytes()).hexdigest()
    result = json.loads(run(*flags, "--provider", sha))
    assert json.loads(run(*direct, "--provider", sha)) == result
    print("Provider witnesses", result["selection"], result["trace"], flush=True)
    assert [row["member"] for row in result["members"]] == ["decode.o"]
    assert {row["path"] for row in result["files"]} == {
        "/usr/bin/player",
        "/usr/lib/libmedia.so",
        "/usr/lib/libplugin.so",
    }
    assert [row["path"] for row in result["selection"]["matches"]] == ["/usr/bin/player", "/usr/lib/libmedia.so"]
    assert result["trace"]["attempts"][0]["opens"][0]["provider"] == "codec.bst"
    assert {row["needed"]: row["status"] for row in result["requirements"]} == {
        "libmedia.so": "resolved",
        "libmissing.so": "missing",
    }
    reverse = json.loads(run(*flags, "--file", "/usr/bin/player"))
    assert any(edge["from"] == sha for edge in reverse["selection"]["matches"][0]["edges"])
    # Validate the installed exporter with the independent SPDX parser and validator.
    write(project / "image.spdx.json", run(*direct[:-2], "--format", "spdx-json"))
    run("pyspdxtools", "-i", "image.spdx.json")
    with tarfile.open(project / "complete.tar", "w") as tar:
        tar.add(project / "image/usr", arcname="usr")
        tar.add(project / "libmissing.so", arcname="usr/lib/libmissing.so")
    write(project / "complete.elf.json", run("bst-elf", "--archive", "image.bst", "complete.tar", "--json"))
    complete = ("bst-sbom", "--image", "complete.tar", "--elf", "complete.elf.json", "--format", "json")
    write(project / "baseline.json", run(*complete))
    gate = ("--baseline", "baseline.json", "--check")
    run(*complete, *gate)
    regression = subprocess.run(
        (*flags, *gate), check=False, cwd=project, env=env, text=True, stdout=subprocess.PIPE, timeout=180
    )
    assert regression.returncode == 1
    diff = json.loads(regression.stdout)["comparison"]
    assert diff["removed"] == ["/usr/lib/libmissing.so"]
    (finding,) = diff["requirements"]["new_unresolved"]
    assert finding["needed"] == "libmissing.so" and finding["consumer"] == "/usr/bin/player"
    write(project / "known.json", regression.stdout)
    run(*flags, "--baseline", "known.json", "--check")
    print("Validated SPDX 2.3 and detected only the newly missing provider", finding)
    print("Verified archive member, strip, dynamic requirement, --as-needed, missing library and plugin.")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="bst-sbom-") as directory:
        check(Path(directory))

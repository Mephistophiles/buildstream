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
"""Build the native private tracer wheel once, outside the project and system PATH."""

import hashlib
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
from urllib.request import urlopen


VERSION = "6.13"
ARCHIVE = f"strace-{VERSION}.tar.xz"
SHA256 = "e209daf0ee038ca5adcc4c277e9273b4d51f46a2ff86da575d36742ac3508a17"


def source(work):
    archive = work / ARCHIVE
    if local := os.environ.get("BST_TOOLS_STRACE_SOURCE"):
        shutil.copyfile(local, archive)
    else:
        with urlopen(f"https://strace.io/files/{VERSION}/{ARCHIVE}", timeout=60) as response:
            archive.write_bytes(response.read(4 * 1024 * 1024))
    if hashlib.sha256(archive.read_bytes()).hexdigest() != SHA256:
        raise SystemExit(f"Wrong SHA-256 for {ARCHIVE}")
    subprocess.run(["tar", "-xJf", ARCHIVE], cwd=work, check=True)
    return work / f"strace-{VERSION}"


def build(work, arch):
    src = source(work)
    env = dict(os.environ, CFLAGS="-Os", LDFLAGS="-static -pthread -s", LC_ALL="C")
    if Path(env.get("CC", "")).name == "musl-gcc":
        # musl-tools supplies libc headers. Use the distribution's Linux UAPI headers.
        target = subprocess.check_output(["gcc", "-dumpmachine"], text=True).strip()
        env["CPPFLAGS"] = f"-idirafter /usr/include/{target} -idirafter /usr/include"
    configure = [
        "./configure",
        # Newer host UAPI definitions (e.g. io_uring on Ubuntu 26.04)
        # can disagree with the fixed layouts in this version's decoders.
        "--enable-bundled=yes",
        "--disable-dependency-tracking",
        "--disable-gcc-Werror",
        "--enable-mpers=no",
        "--without-libdw", "--without-libunwind", "--without-libiberty", "--without-libselinux",
    ]
    for cmd in (configure, ["make", "-s", "-C", "src", f"-j{min(os.cpu_count() or 1, 8)}"]):
        subprocess.run(cmd, check=True, cwd=src, env=env, stdout=subprocess.DEVNULL)
    binary = src / "src/strace"
    headers = subprocess.check_output(["readelf", "-lW", binary], text=True, env=env)
    if "INTERP" in headers or "DYNAMIC" in headers:
        raise SystemExit("Expected a fully static strace")
    subprocess.run([binary, "-V"], stdout=subprocess.DEVNULL, check=True, timeout=10)

    package = work / "wheel"
    data = package / "bst_tools_strace"
    data.mkdir(parents=True)
    shutil.copy(binary, data / "strace")
    for name in ("COPYING", "LGPL-2.1-or-later"):
        shutil.copy(src / name, package / name)
    # Include the matching upstream source and build recipe in each wheel.
    shutil.copy(work / ARCHIVE, data)
    shutil.copy(__file__, data)
    if Path(env.get("CC", "")).name == "musl-gcc":
        shutil.copy("/usr/share/doc/musl/copyright", package / "COPYING.musl")
    (package / "pyproject.toml").write_text(f"""[build-system]
requires = ["setuptools>=77"]
build-backend = "setuptools.build_meta"

[project]
name = "bst-tools-strace"
version = "{VERSION}"
description = "Private static strace for bst-tools on Linux"
license-files = ["COPYING*", "LGPL-2.1-or-later"]

[tool.setuptools]
packages = ["bst_tools_strace"]

[tool.setuptools.package-data]
bst_tools_strace = ["strace", "{ARCHIVE}", "build_strace.py"]
""")
    (package / "setup.cfg").write_text(f"[bdist_wheel]\nplat_name = linux_{arch}\n")
    subprocess.run(
        [sys.executable, "-I", "-m", "pip", "wheel", "--no-deps", "--wheel-dir", work, package],
        check=True, stdout=sys.stderr,
    )


def main(cache):
    arch = platform.machine()
    if sys.platform != "linux" or arch not in ("x86_64", "aarch64"):
        raise SystemExit("Bundled strace requires Linux x86_64 or aarch64. Use --system-strace.")
    name = f"bst_tools_strace-{VERSION}-py3-none-linux_{arch}.whl"
    if supplied := os.environ.get("BST_TOOLS_STRACE_WHEEL"):
        wheel = Path(supplied).resolve()
        if wheel.name != name or not wheel.is_file():
            raise SystemExit(f"Expected a local {name} wheel")
        return wheel
    cache.mkdir(parents=True, mode=0o700, exist_ok=True)
    wheel = cache / name
    if not wheel.exists():
        print(f"Building {name} from verified upstream source...", file=sys.stderr)
        with tempfile.TemporaryDirectory(dir=cache) as tmp:
            work = Path(tmp)
            build(work, arch)
            (work / name).replace(wheel)
    return wheel


if __name__ == "__main__":
    print(main(Path(sys.argv[1]).resolve()))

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
"""Prepare an action-private system strace without mounting host system directories."""

from functools import lru_cache
from importlib.metadata import PackageNotFoundError, distribution
import os
from pathlib import Path
import shutil

from bst_tools.core.process import CommandRunner


SYSTEM_PATH = "/usr/bin:/bin"


def bundled_strace():
    try:
        binary = distribution("bst-tools-strace").locate_file("bst_tools_strace/strace")
    except PackageNotFoundError:
        return None
    return binary if binary.is_file() and os.access(binary, os.X_OK) else None


def system_strace():
    # Never run ldd on a binary found through a project or user PATH.
    return shutil.which("strace", path=SYSTEM_PATH)


def runtime_files(output):
    """Map Linux ldd output to the interpreter and the names it must resolve."""
    libraries = {}
    loader = None
    for line in output.splitlines():
        parts = line.split()
        if not parts or parts[0].startswith(("linux-vdso", "linux-gate")):
            continue
        if len(parts) >= 3 and parts[1] == "=>":
            name, source = parts[0], parts[2]
            if not os.path.isabs(source) or "/" in name or name in (".", "..", "strace", "events"):
                raise ValueError("Unresolved host library")
            libraries[name] = source
        elif parts[0].startswith("/") and Path(parts[0]).name.startswith(("ld-linux", "ld-musl", "ld.so", "ld64")):
            loader = Path(parts[0]).name
            libraries[loader] = parts[0]
        else:
            raise ValueError("Unsupported host runtime")
    if not loader:
        raise ValueError("Missing host loader")
    return loader, libraries


@lru_cache(maxsize=1)
def _runtime(binary):
    # Cache only the list of trusted sources, never files exposed to a prior build.
    result = CommandRunner()(
        ["/usr/bin/ldd", binary], cwd="/", env={"PATH": SYSTEM_PATH, "LC_ALL": "C"}, timeout=5, limit=65536
    )
    if result.timed_out or result.truncated:
        raise ValueError("Host ldd failed")
    if "not a dynamic executable" in result.stderr or result.stdout.strip() == "statically linked":
        return None, {}
    if result.returncode:
        raise ValueError("Host ldd failed")
    return runtime_files(result.stdout)


def stage_tracer(binary, directory, mount, *, bundled=False):
    """Copy regular files only. Never change PATH or LD_LIBRARY_PATH in the action."""
    loader, libraries = (None, {}) if bundled else _runtime(binary)
    for name, source in {"strace": binary, **libraries}.items():
        target = directory / name
        shutil.copyfile(source, target)
        executable = name in ("strace", loader)
        target.chmod(0o555 if executable else 0o444)
        if executable and not os.access(target, os.X_OK):
            raise ValueError("Host tracer is not executable")
    prefix = []
    if loader:
        prefix.append(f"{mount}/{loader}")
        if not loader.startswith("ld-musl"):
            prefix.append("--inhibit-cache")
        prefix.extend(["--library-path", mount])
    return [*prefix, f"{mount}/strace"]

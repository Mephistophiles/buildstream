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
"""Run inside the staged pipx interpreter. Never load a user project."""

import json
import subprocess
import sys
from importlib.metadata import PackageNotFoundError, distribution, version
from pathlib import Path


def check_plugin(name, status, detail, *args):
    if status != "ok":
        raise SystemExit(f"{name}: {detail}")


def verify(selected, private):
    root = Path(sys.prefix)
    data = json.loads((root / "pipx_metadata.json").read_text())
    if selected.stat().st_size:
        resolved = json.loads(selected.with_name("resolved.json").read_text())
        for name, expected in resolved.items():
            try:
                actual = version(name)
            except PackageNotFoundError:
                raise SystemExit(f"Candidate is missing {name}=={expected}") from None
            if actual != expected:
                raise SystemExit(f"Candidate differs from resolution for {name}: expected {expected}, got {actual}")
    names = data["main_package"]["apps"]
    actual = [ep.name for ep in distribution("bst-tools").entry_points if ep.group == "console_scripts"]
    if sorted(names) != sorted(actual) or "bst-print" not in names:
        raise SystemExit("pipx commands do not match installed entry points")
    for name in names:
        if Path(name).name != name or not name.startswith("bst-"):
            raise SystemExit(f"Invalid command {name!r}")
        subprocess.run([root / "bin" / name, "--help"], check=True, stdout=subprocess.DEVNULL, timeout=30)
    if selected.stat().st_size:
        from bst_tools.tree.doctor_project import plugins
        from bst_tools.tree.plugin_profile import read_profile

        plugins(check_plugin, {}, read_profile(selected), show_names=False)
    if private:
        from bst_tools.tree.trace_host import bundled_strace

        tracer = bundled_strace()
        if not tracer:
            raise SystemExit("Missing private tracer")
        subprocess.run([tracer, "-V"], check=True, timeout=15, stdout=subprocess.DEVNULL)


if __name__ == "__main__":
    verify(Path(sys.argv[1]), sys.argv[2] == "private")

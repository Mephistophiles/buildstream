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
"""Publish only the console scripts owned by the installed bst-tools wheel."""

from importlib.metadata import distribution
import os
from pathlib import Path
import sys
import tempfile


def publish(venvs, directory, mode):
    current = (venvs / "bst-tools/bin").resolve()
    legacy = (venvs / "bst-cas/bin").resolve()
    destination = legacy if mode == "rollback" else current
    sources = {current} if mode == "install" else {current, legacy}
    names = sorted(ep.name for ep in distribution("bst-tools").entry_points if ep.group == "console_scripts")
    changes = []
    retire = []
    for name in names:
        link = directory / name
        target = destination / name
        # The retained 32-command environment predates bst-doctor.
        if mode == "rollback" and name == "bst-doctor" and not target.exists():
            if link.is_symlink() and link.resolve() == current / name:
                retire.append(link)
            continue
        if not target.is_file() or not os.access(target, os.X_OK):
            raise SystemExit(f"Missing executable {target}. No links changed.")
        if link.is_symlink():
            if link.resolve() not in {source / name for source in sources}:
                raise SystemExit(f"Refusing to replace unrelated link {link}.")
            if link.resolve() == target:
                continue
        elif link.exists():
            raise SystemExit(f"Refusing to replace existing file {link}.")
        changes.append((link, target))

    directory.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        staged = Path(tmp)
        for link, target in changes:
            (staged / link.name).symlink_to(target)
        for link, _ in changes:
            (staged / link.name).replace(link)
        for link in retire:
            link.unlink()
    print(f"Using {sum((destination / name).is_file() for name in names)} commands from {destination} in {directory}")


if __name__ == "__main__":
    publish(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3])

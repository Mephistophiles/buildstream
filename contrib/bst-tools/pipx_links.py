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
"""Plan and journal a pipx suite switch. Only replace known command links."""

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path


def link_value(path):
    if path.is_symlink():
        return os.readlink(path)
    if path.exists():
        raise SystemExit(f"Refusing to replace existing file {path}.")
    return None


def plan(venvs, directory, mode, names, candidate=None):
    current = venvs / "bst-tools/bin"
    legacy = venvs / "bst-cas/bin"
    destination = legacy if mode == "rollback" else current
    sources = {current} if mode == "install" else {current, legacy}
    changes = []
    for name in sorted(names):
        if not name.startswith("bst-") or Path(name).name != name:
            raise SystemExit(f"Invalid command name {name!r}")
        link = directory / name
        target = destination / name
        # The retained 32-command environment predates bst-doctor.
        if mode == "rollback" and name == "bst-doctor" and not target.exists():
            if link.is_symlink() and link.resolve() == current / name:
                changes.append((name, link_value(link), None))
            continue
        executable = candidate / "bin" / name if candidate else target
        if not executable.is_file() or not os.access(executable, os.X_OK):
            raise SystemExit(f"Missing executable {executable}. No links changed.")
        before = link_value(link)
        if before is not None:
            if link.resolve() not in {source / name for source in sources}:
                raise SystemExit(f"Refusing to replace unrelated link {link}.")
            if link.resolve() == target:
                continue
        changes.append((name, before, str(target)))
    return changes


def replace_link(path, before, after):
    actual = link_value(path)
    if actual == after:
        return
    if actual != before:
        raise SystemExit(f"Refusing to replace changed link {path}.")
    if after is None:
        path.unlink()
    elif before is None:
        path.symlink_to(after)
    else:
        with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
            staged = Path(tmp) / path.name
            staged.symlink_to(after)
            staged.replace(path)


def recover(state, live):
    journal = state / "pending.json"
    stage = state / "stage"
    if journal.exists():
        transaction = json.loads(journal.read_text())
        previous = stage / "previous"
        candidate = stage / "venvs/bst-tools"
        if previous.exists() or transaction["fresh"]:
            if live.exists() and not candidate.exists():
                live.rename(candidate)
            if previous.exists():
                previous.rename(live)
        for name, before, after in reversed(transaction["links"]):
            replace_link(Path(transaction["bin"]) / name, after, before)
        journal.unlink()
        print("Restored the previous bst-tools installation.")
    if stage.exists():
        shutil.rmtree(stage)


def switch(state, live, directory, changes, candidate=None):
    """The journal is the commit boundary. Recovery can itself be retried."""
    directory.mkdir(parents=True, exist_ok=True)
    journal = state / "pending.json"
    pending = state / "writing.json"
    pending.write_text(json.dumps({"bin": str(directory), "fresh": not live.exists(), "links": changes}))
    pending.replace(journal)
    if candidate:
        if live.exists():
            live.rename(state / "stage/previous")
        candidate.rename(live)
    for name, before, after in changes:
        replace_link(directory / name, before, after)
    if candidate:
        # Exercise the actual final shebang before committing the switch.
        subprocess.run([live / "bin/bst-print", "--help"], check=True, stdout=subprocess.DEVNULL, timeout=30)
    journal.unlink()

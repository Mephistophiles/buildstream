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
"""Check link ownership without modifying the developer's pipx environment."""

import runpy
from pathlib import Path

import pytest

links = runpy.run_path(str(Path(__file__).resolve().parents[2] / "pipx_links.py"))


def publish(venvs, directory, mode):
    from importlib.metadata import distribution

    names = [e.name for e in distribution("bst-tools").entry_points if e.group == "console_scripts"]
    changes = links["plan"](venvs, directory, mode, names)
    links["switch"](venvs.parent, venvs / "bst-tools", directory, changes)


@pytest.mark.parametrize("foreign", ["file", "symlink"])
def test_foreign_command_prevents_any_link_changes(tmp_path, foreign):
    from importlib.metadata import distribution

    names = sorted(e.name for e in distribution("bst-tools").entry_points if e.group == "console_scripts")
    venvs = tmp_path / "venvs"
    directory = tmp_path / "bin"
    directory.mkdir()
    new = venvs / "bst-tools/bin"
    new.mkdir(parents=True)
    for name in names:
        (new / name).touch(mode=0o755)
    old = directory / names[0]
    target = venvs / "bst-cas/bin" / names[0]
    old.symlink_to(target)
    other = directory / names[-1]
    if foreign == "file":
        other.write_text("unrelated")
    else:
        other.symlink_to(tmp_path / "another-environment")
    with pytest.raises(SystemExit, match="Refusing"):
        publish(venvs, directory, "migrate")
    assert old.readlink() == target
    assert set(directory.iterdir()) == {old, other}
    if foreign == "file":
        assert other.read_text() == "unrelated"
    else:
        assert other.readlink() == tmp_path / "another-environment"


def test_legacy_rollback_retires_only_owned_doctor_link(tmp_path):
    from importlib.metadata import distribution

    names = {e.name for e in distribution("bst-tools").entry_points if e.group == "console_scripts"}
    directory = tmp_path / "bin"
    venvs = tmp_path / "venvs"
    for package in ("bst-tools", "bst-cas"):
        scripts = venvs / package / "bin"
        scripts.mkdir(parents=True)
        for name in names:
            if name != "bst-doctor" or package == "bst-tools":
                (scripts / name).touch(mode=0o755)
    publish(venvs, directory, "migrate")
    doctor = directory / "bst-doctor"
    assert doctor.is_symlink()
    publish(venvs, directory, "rollback")
    assert not doctor.is_symlink()
    assert (directory / "bst-print").resolve() == venvs / "bst-cas/bin/bst-print"
    doctor.write_text("unrelated")
    publish(venvs, directory, "rollback")
    assert doctor.read_text() == "unrelated"


@pytest.mark.parametrize("cut", ["planned", "backed-up", "switched", "partial-links", "all-links"])
def test_interrupted_publication_restores_old_environment_and_exact_links(tmp_path, cut):
    import json
    import subprocess

    state = tmp_path / "state"
    stage = state / "stage"
    live = tmp_path / "venvs/bst-tools"
    candidate = stage / "venvs/bst-tools"
    directory = tmp_path / "bin"
    directory.mkdir()
    for root, message in [(live, "old"), (candidate, "new")]:
        (root / "bin").mkdir(parents=True)
        tool = root / "bin/bst-print"
        tool.write_text(f"#!/bin/sh\necho {message}\n")
        tool.chmod(0o755)
    legacy = "../venvs/bst-cas/bin/bst-cas"
    (directory / "bst-cas").symlink_to(legacy)
    (directory / "bst-print").symlink_to(live / "bin/bst-print")
    (directory / "other").symlink_to("untouched")
    changes = [("bst-cas", legacy, str(live / "bin/bst-cas")), ("bst-doctor", None, str(live / "bin/bst-doctor"))]
    (state / "pending.json").write_text(json.dumps({"bin": str(directory), "fresh": False, "links": changes}))
    if cut != "planned":
        live.rename(stage / "previous")
    if cut not in ("planned", "backed-up"):
        candidate.rename(live)
    if cut in ("partial-links", "all-links"):
        for name, old, new in changes[: 1 if cut == "partial-links" else 2]:
            links["replace_link"](directory / name, old, new)
    for _ in range(2):
        links["recover"](state, live)
    assert subprocess.check_output([directory / "bst-print"], text=True).strip() == "old"
    assert (directory / "bst-cas").readlink() == Path(legacy)
    assert not (directory / "bst-doctor").is_symlink()
    assert (directory / "other").readlink() == Path("untouched")
    assert not stage.exists()


@pytest.mark.parametrize("fresh", [True, False])
def test_failure_mid_publication(tmp_path, monkeypatch, fresh):
    state = tmp_path / "state"
    live = tmp_path / "venvs/bst-tools"
    live.parent.mkdir()
    if not fresh:
        live.mkdir()
        (live / "version").write_text("1")
    candidate = state / "stage/venvs/bst-tools"
    candidate.mkdir(parents=True)
    (candidate / "version").write_text("2")
    directory = tmp_path / "bin"
    changes = [(name, None, str(live / "bin" / name)) for name in ("bst-cas", "bst-print")]

    def fail_second(link, old, new):
        if link.name == "bst-print" and new:
            raise OSError("publication failed")
        links["replace_link"](link, old, new)

    monkeypatch.setitem(links["switch"].__globals__, "replace_link", fail_second)
    with pytest.raises(OSError, match="publication failed"):
        try:
            links["switch"](state, live, directory, changes, candidate)
        finally:
            links["recover"](state, live)
    assert not list(directory.iterdir())
    if fresh:
        assert not live.exists()
    else:
        assert (live / "version").read_text() == "1"

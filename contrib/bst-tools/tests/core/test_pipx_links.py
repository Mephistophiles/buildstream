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

from pathlib import Path
import runpy

import pytest

publish = runpy.run_path(str(Path(__file__).resolve().parents[2] / "pipx_links.py"))["publish"]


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

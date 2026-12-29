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
"""The plugin file is a strict, explicit subset of pip input."""

import subprocess
from pathlib import Path

import pytest

from bst_tools.tree.plugin_profile import LIVE_BST_VERSION, read_profile

SUITE = Path(__file__).resolve().parents[2]


def test_profile(tmp_path):
    pins = tmp_path / "plugin pins"
    pins.write_text("# approved\n Demo_Pkg.Name == 1.0rc1+build.2 # review\n")
    assert read_profile(pins) == {"demo-pkg-name": "1.0rc1+build.2"}
    pins.write_text("BuildStream>=2.8, <2.9\nDemo!=1.0.*\n")
    assert read_profile(pins, constraints=True) == {
        "buildstream": ">=2.8,<2.9",
        "demo": "!=1.0.*",
    }
    assert (
        f'"BuildStream=={LIVE_BST_VERSION}"' in (SUITE / "pyproject.toml").read_text()
    )


@pytest.mark.parametrize(
    "line",
    [
        "demo>=1",
        "demo==1.*",
        "# empty",
        "demo",
        "demo==1\nDEMO==2",
        "bst_tools==1",
        "BUILDSTREAM==2.8.2",
        "pip==1",
        "-r other",
        "--index-url https://example.com",
        "demo @ file:///tmp",
        "demo==1; python_version>'3'",
        "demo[tools]==1",
        "#" * 65537,
    ],
)
def test_reject_unsafe_or_unpinned_profile(tmp_path, line):
    path = tmp_path / "pins"
    path.write_text(line)
    with pytest.raises(ValueError):
        read_profile(path)


@pytest.mark.parametrize(
    "args",
    [
        ["--constraints", "file"],
        ["--plugins", "--dry-run"],
        ["--dry-run"],
        ["--plugins", "file", "--no-trace"],
        ["--rollback", "--plugins", "file"],
    ],
)
def test_invalid_install_mode_before_pipx(args):
    result = subprocess.run(
        ["bash", SUITE.parent / "install-bst-tools.sh", *args],
        capture_output=True,
        check=False,
    )
    assert result.returncode == 2, result

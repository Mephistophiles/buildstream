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
"""Public bst selection is isolated per operation, including the no-engine case."""

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from bst_tools.core import runtime
from bst_tools.core.project import Project
from bst_tools.tree import adapter, doctor, snapshot


def executable(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n" + body + "\n")
    path.chmod(0o700)
    return path


@pytest.fixture
def engines(tmp_path, monkeypatch):
    private = tmp_path / "private tools/bin/bst"
    external = tmp_path / "public/bin/bst"
    monkeypatch.setattr(
        runtime, "sys", SimpleNamespace(prefix="venv", base_prefix="base")
    )
    monkeypatch.setattr(
        runtime, "sysconfig", SimpleNamespace(get_path=lambda name: str(private.parent))
    )
    monkeypatch.setenv("PATH", str(external.parent))
    monkeypatch.delenv("BST_TOOLS_BST", raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    return private, external


def test_precedence_and_per_operation_binding(engines, monkeypatch):
    private, external = engines
    with pytest.raises(ValueError, match="missing from PATH"):
        runtime.resolve_bst()
    executable(private, "exit 1")
    project = Project("/a project", [("arch", "x86_64")])
    executable(external, "exit 2")
    assert project.checkout_command("a.bst")[:8] == [
        str(private),
        "--no-colors",
        "--strict",
        "-C",
        "/a project",
        "--option",
        "arch",
        "x86_64",
    ]
    assert all(c[0] == "bst" for c in project.commands("a.bst").values())
    assert runtime.resolve_bst() == runtime.BstRuntime(str(external), "PATH")
    monkeypatch.setenv("BST_TOOLS_BST", "private")
    assert runtime.resolve_bst() == runtime.BstRuntime(str(private), "private")
    private.chmod(0o600)
    with pytest.raises(ValueError, match="private"):
        runtime.resolve_bst()
    monkeypatch.setenv("BST_TOOLS_BST", "auto")
    assert runtime.resolve_bst().executable == str(external)
    private.chmod(0o700)
    monkeypatch.setattr(runtime.sys, "prefix", "base")
    external.unlink()
    with pytest.raises(ValueError, match="missing from PATH"):
        runtime.resolve_bst()


def test_explicit_choice_and_provenance(engines, tmp_path, monkeypatch):
    for path in engines:
        executable(path, "exit 1")
    other = executable(tmp_path / "local fork", "exit 0")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("BST_TOOLS_BST", "./local fork")
    assert runtime.resolve_bst() == runtime.BstRuntime(str(other), "explicit")
    assert adapter.provenance_command()[0] == str(other)
    other.unlink()
    with pytest.raises(ValueError, match="BST_TOOLS_BST"):
        runtime.resolve_bst()
    launcher = executable(tmp_path / "bst-tree/provenance/bst-provenance", "exit 0")
    assert adapter.provenance_command()[0] == str(launcher)


def test_failed_project_is_never_retried(engines, tmp_path, monkeypatch, capsys):
    private, external = engines
    monkeypatch.chdir(tmp_path)
    executable(private, "echo private > retry; exit 1")
    executable(
        external,
        """
case "$*" in
    *--version) echo 2.8.2 ;;
    *) echo "plugin rejected project" >&2; exit 7 ;;
esac""",
    )
    assert snapshot.main(["app.bst"]) == 2
    assert "plugin rejected project" in capsys.readouterr().err
    assert not (tmp_path / "retry").exists()


def test_offline_conversion_ignores_invalid_choice(engines, tmp_path, monkeypatch):
    monkeypatch.setenv("BST_TOOLS_BST", "/missing/explicit")
    source = Path(__file__).parents[1] / "tree/contracts/after.json"
    assert (
        snapshot.main(
            ["--from-snapshot", str(source), "-o", str(tmp_path / "converted.json")]
        )
        == 0
    )


@pytest.mark.parametrize(
    "reply,expected,status",
    [
        ("echo 2.8.2", "2.8.2", "ok"),
        ("echo 2.8.2rc1", None, "warning"),
        ("echo 'bst 2.8.0+SECRET'", "2.8.0", "warning"),
        ("echo 'SECRET'; exit 2", None, "warning"),
        ("echo '2.8.2'; echo 'SECRET'", None, "warning"),
    ],
)
def test_doctor_version_is_bounded_and_redacted(engines, reply, expected, status):
    private, external = engines
    executable(private, "exit 1")
    executable(
        external,
        'test "$#" = 1 && test "$1" = --version || exit 3\necho SECRET >&2\n' + reply,
    )
    rows, versions = [], {}
    doctor._live_bst(lambda *row: rows.append(row), versions, 1)
    assert versions["bst"] == expected
    assert rows[0][:2] == ("host.bst", status)
    assert "PATH" in rows[0][2]
    raw = json.dumps([rows, versions])
    assert "SECRET" not in raw and os.fspath(external) not in raw

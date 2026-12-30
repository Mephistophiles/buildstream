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
import json
import threading
import pytest
from bst_tools.core.archive import Archive
from bst_tools.tree.size import main
from bst_tools.tree.model import Graph, write_snapshot
from bst_tools.tree.size import size_report
import io
import tarfile


def archive(path, files):
    with tarfile.open(path, "w") as bundle:
        for name, data in files:
            member = tarfile.TarInfo(name)
            member.size = len(data)
            bundle.addfile(member, io.BytesIO(data))
    return path


def graph():
    return Graph(
        ["a", "b"],
        {n: {"kind": "import", "key": None, "source_info": None, "workspace": False} for n in ("a", "b", "shared")},
        {("a", "shared"): frozenset(["run"]), ("b", "shared"): frozenset(["run"])},
        {},
    )


def test_size_counts_shared_nodes_once_and_content_separately(tmp_path):
    manifests = {}
    for name, files in [
        ("a", [("a", b"123"), ("copy", b"123")]),
        ("b", [("b", b"12345")]),
        ("shared", [("shared", b"123")]),
    ]:
        manifests[name] = Archive(archive(tmp_path / (name + ".tar"), files), threading.Event()).scan().entries
    report = size_report(graph(), manifests)
    assert report["total"]["file_bytes"] == 14 and report["total"]["content_unique_bytes"] == 8
    assert report["roots"][0]["closure"]["file_bytes"] == 9
    assert report["roots"][0]["exclusive"]["file_bytes"] == 6
    assert report["roots"][1]["exclusive"]["file_bytes"] == 5
    del manifests["shared"]
    report = size_report(graph(), manifests)
    assert not report["coverage"]["complete"] and report["total"]["file_bytes"] is None
    assert report["total"]["known_file_bytes"] == 11


def test_offline_size_cli_snapshot_budget_and_missing(tmp_path, capsys):
    g = graph()
    snapshot = tmp_path / "graph.json"
    write_snapshot(g, snapshot)
    args = ["--snapshot", str(snapshot), "--format", "json"]
    for name in g.nodes:
        path = archive(tmp_path / (name + ".tar"), [(name, b"data")])
        args += ["--archive", name, str(path)]
    assert main([*args, "--check-max", "11"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["total"]["file_bytes"] == 12 and report["total"]["content_unique_bytes"] == 4
    assert main(args[:-3]) == 2
    assert json.loads(capsys.readouterr().out)["coverage"]["missing"] == ["shared"]
    assert main(["--archive", "a", str(tmp_path / "a.tar")]) == 0
    assert "4 B" in capsys.readouterr().out


def test_shared_archive_hardlink_counts_paths_and_missing_occurrences(tmp_path, capsys):
    snapshot = tmp_path / "graph.json"
    write_snapshot(graph(), snapshot)
    args = ["--snapshot", str(snapshot), "--format", "json"]
    for name in ("a", "b"):
        path = archive(tmp_path / (name + ".tar"), [(name, b"same")])
        args.extend(["--archive", name, str(path)])
    assert main(args) == 2
    incomplete = json.loads(capsys.readouterr().out)
    for row in incomplete["roots"]:
        assert row["closure"]["missing"] == ["shared"]
        assert row["closure"]["file_bytes"] is None
        assert row["closure"]["known_file_bytes"] == row["exclusive"]["file_bytes"] == 4

    path = archive(tmp_path / "shared.tar", [("file", b"same")])
    with tarfile.open(path, "a") as bundle:
        link = tarfile.TarInfo("other")
        link.type = tarfile.LNKTYPE
        link.linkname = "file"
        bundle.addfile(link)
    assert main([*args, "--archive", "shared", str(path)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["total"]["file_bytes"] == 16
    assert report["total"]["content_unique_bytes"] == 4
    for row in report["roots"]:
        assert row["closure"]["file_bytes"] == 12
        assert row["closure"]["regular_file_paths"] == 3
        assert row["closure"]["content_unique_bytes"] == row["exclusive"]["file_bytes"] == 4

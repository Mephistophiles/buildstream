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
"""Cross-tool contracts against real CAS blobs; a checkout call is a test failure."""

import json
from pathlib import Path
import shutil
import subprocess

import pytest

from bst_tools.cas.index import Index


@pytest.fixture
def project(cas, monkeypatch):
    text = cas.put(b"before\nneedle\nafter\n")
    root = cas.tree(files=[("data.txt", text, False)], links=[("outside", "/etc/passwd")])

    class Project:
        roots = {"one.bst": root, "two.bst": root}

        def __init__(self, *args, **kwargs):
            from ruamel.yaml import YAML
            self.yaml = YAML(typ="safe")

        def report(self, names, fields, *args):
            return [
                {
                    field: {
                        "name": name,
                    "env": "{}",
                        "kind": "stack" if name == "product.bst" else "import",
                        "full-key": "key-" + name,
                        "artifact-cas-digest": self.roots.get(name, ""),
                    }[field]
                    for field in fields
                }
                for name in names
            ]

        def graph(self, *args):
            from bst_tools.core.project import Graph

            nodes = {
                n: {"kind": "import", "state": "cached", "full-key": "key-" + n, "build-deps": [], "runtime-deps": []}
                for n in self.roots
            }
            nodes["product.bst"] = {
                "kind": "stack",
                "state": "buildable",
                "full-key": "key-product.bst",
                "build-deps": [],
                "runtime-deps": list(self.roots),
            }
            return Graph(nodes, ["product.bst"], set(nodes), "all")

        def select(self, *args, **kwargs):
            return {n: "" for n in [*self.roots, "product.bst"]}

        def listings(self, *_):
            pytest.fail("CAS mode must not request text listings")

        def checkout_command(self, *_):
            pytest.fail("CAS mode must not export tar")

    return Project


def test_blame_and_grep_share_tree_without_listing_or_checkout(cas, database, project, monkeypatch, capsys):
    from bst_tools.blame import cli as blame
    from bst_tools.grep import cli as grep

    monkeypatch.setattr(blame, "Project", project)
    args = ["--cas-directory", str(cas.directory), "--cas-index", str(database), "--json"]
    assert blame.main([*args, "--compare-content", "/data.txt", "product.bst"]) == 0
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert rows[0]["content_comparison"] == "identical"
    assert {o["element"] for o in rows[0]["owners"]} == {"one.bst", "two.bst"}
    assert rows[-1]["coverage"]["cas_index"]["trees"] == 1
    assert rows[-1]["coverage"]["cas_index"]["identity_queries"] == 2
    assert rows[-1]["coverage"]["cas_index"]["shared_tree_reuses"] == 1
    if shutil.which("rg") is None:
        pytest.skip("Install ripgrep")
    monkeypatch.setattr(grep, "Project", project)
    assert grep.main([*args, "--in", "artifacts", "-g", "*.txt", "needle", "product.bst"]) == 0
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    matches = [r for r in rows if r["type"] == "match"]
    assert [r["element"] for r in matches] == ["one.bst", "two.bst"]
    assert all(r["path"] == "data.txt" and r["line"] == 2 for r in matches)
    assert all(r["origin"].startswith("cas:") for r in matches)
    assert rows[-1]["cas_index"]["shared_tree_reuses"] == 1
    assert rows[-1]["skipped"] == ["product.bst"]
    # An indexed tree cannot hide missing bodies, even in ownership-only mode.
    cas.path(project.roots["one.bst"]).unlink()
    assert blame.main([*args, "/data.txt", "product.bst"]) == 2
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert not rows[-1]["coverage"]["complete"]


def test_elf_analysis_reuses_digest_cache_without_checkout(cas, database, project, monkeypatch, capsys):
    from bst_tools.elf import cli as elf

    if not Path("/bin/true").exists():
        pytest.skip("Need an ELF fixture")
    binary = cas.put(Path("/bin/true").read_bytes())
    root = cas.tree(files=[("app", binary, True)])
    project.roots = {"one.bst": root}
    monkeypatch.setattr(elf, "Project", project)
    args = ["--cas-directory", str(cas.directory), "--cas-index", str(database), "--json", "product.bst"]
    assert elf.main(args) == 0
    first = json.loads(capsys.readouterr().out)
    assert first["coverage"]["complete"]
    assert first["files"][0]["artifact_digest"] == root
    assert first["files"][0]["artifact_key"] == "key-one.bst"
    assert first["files"][0]["mode"] is None and first["files"][0]["executable"]
    assert first["coverage"]["cas_index"]["analysis_misses"] == 1
    monkeypatch.setattr("bst_tools.elf.elf.read_elf", lambda _: pytest.fail("unchanged ELF must use cached analysis"))
    assert elf.main(args) == 0
    second = json.loads(capsys.readouterr().out)
    assert second["files"] == first["files"]
    assert second["coverage"]["cas_index"]["analysis_hits"] == 1


def test_size_uses_digests_and_shared_tree_once(tmp_path, cas, database, project, monkeypatch, capsys, stub_bst):
    from bst_tools.tree import api, size
    from bst_tools.tree.model import Graph

    graph = Graph(
        ["one.bst", "two.bst"],
        {n: {"kind": "import", "key": "a" * 64, "source_info": None, "workspace": False} for n in project.roots},
        {},
        {},
    )
    monkeypatch.setattr(size, "capture", lambda *args, **kwargs: graph)

    class Runner:
        def __init__(self, *_):
            pass

        def __call__(self, argv):
            assert "show" in argv and "checkout" not in argv
            names = argv[argv.index("--") + 1 :]
            template = argv[argv.index("--format") + 1]
            records = project().report(names, ("name", "full-key", "artifact-cas-digest"))
            output = ""
            for record in records:
                record["full-key"] = graph.nodes[record["name"]]["key"]
                row = template
                for field, value in record.items():
                    row = row.replace("%{" + field + "}", value)
                output += row
            return subprocess.CompletedProcess(argv, 0, output)

        def cancel(self):
            pass

    monkeypatch.setattr(size, "CliRunner", Runner)
    args = [
        "one.bst",
        "two.bst",
        "--format",
        "json",
        "--cas-directory",
        str(cas.directory),
        "--cas-index",
        str(database),
    ]
    assert size.main(args) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["total"]["file_bytes"] == 40
    assert report["total"]["content_unique_bytes"] == 20
    assert report["coverage"]["cas_index"]["trees"] == 1
    assert report["coverage"]["cas_index"]["shared_tree_reuses"] == 1
    assert [r["exclusive"]["file_bytes"] for r in report["roots"]] == [20, 20]

    path = tmp_path / "cas.du"
    path.write_text(json.dumps(report))
    sizes = api.read_sizes(path)
    rules = [{"type": "size-growth", "id": "bytes", "severity": "error", "max-increase": 0, "require-bound": True}]
    result = api.lint(graph, rules, baseline=graph, sizes=(sizes, sizes))
    assert result["metrics"][0]["size_evidence"]["after"] == {"cas": 1}
    assert report["elements"][0]["measurement"]["tree"] == project.roots["one.bst"]

    # The same CAS tree backs three logical elements. Only the dependency
    # shared in the graph is excluded from both roots' exclusive sizes.
    project.roots["shared.bst"] = project.roots["one.bst"]
    graph.nodes["shared.bst"] = {"kind": "import", "key": "key-shared.bst"}
    for name in graph.targets:
        graph.edges[name, "shared.bst"] = frozenset(["build"])
    assert size.main([*args, "--scope", "build"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["total"]["file_bytes"] == 60
    assert report["total"]["content_unique_bytes"] == 20
    assert report["coverage"]["cas_index"]["shared_tree_reuses"] == 2
    for row in report["roots"]:
        assert row["closure"]["file_bytes"] == 40
        assert row["closure"]["content_unique_bytes"] == row["exclusive"]["file_bytes"] == 20


def test_wire_projection_matches_buildstream_proto(cas, database):
    native = pytest.importorskip("buildstream._protos.build.bazel.remote.execution.v2.remote_execution_pb2")
    body = cas.put(b"data")
    directory = native.Directory()
    file = directory.files.add(name="file", is_executable=True)
    file.digest.hash, size = body.split("/")
    file.digest.size_bytes = int(size)
    file.node_properties.mtime.seconds = 100
    file.node_properties.unix_mode.value = 0o755
    root = cas.put(directory.SerializeToString())
    with Index(cas.directory, database) as index:
        assert index.tree(root)[0]["digest"] == body


@pytest.mark.parametrize(
    "tool,legacy,canonical,expected",
    [
        ("blame", ["blame", "--json", "/data.txt"], ["--cas", "--format", "jsonl", "/data.txt"], 0),
        ("blame", ["--json", "find", "data*.txt"], ["--cas", "--jsonl", "--glob", "*/data*.txt"], 0),
        ("blame", ["find", "usr/lib/*.so"], ["--cas", "--glob", "/usr/lib/*.so"], 0),
        ("blame", ["find", "absent"], ["--cas", "--glob", "*/absent"], 1),
        ("grep", ["grep", "--json", "-F", "needle"], ["--in", "artifacts", "--jsonl", "-F", "needle"], 0),
        ("grep", ["grep", "-F", "no matches"], ["--in", "artifacts", "-F", "no matches"], 1),
        ("elf", ["--json", "elf", "--check"], ["--cas", "--format", "json", "--check"], 1),
    ],
)
def test_legacy_and_direct_output_match(cas, tmp_path, project, monkeypatch, capsys, tool, legacy, canonical, expected):
    from importlib import import_module
    from bst_tools.cas.cli import main as legacy_main

    target = import_module("bst_tools." + tool + ".cli")
    monkeypatch.setattr(target, "Project", project)
    if tool == "elf":
        binary = cas.put(Path("/bin/true").read_bytes())
        tree = cas.tree(files=[("app", binary, True)])
    else:
        body = cas.put(b"needle\n")
        lib = cas.tree(files=[("demo.so", body, False)])
        usr = cas.tree(directories=[("lib", lib)])
        tree = cas.tree(files=[("data.txt", body, False)], directories=[("usr", usr)])
    project.roots = {"one.bst": tree}

    # Test with no bst-* programs on PATH. Only real ripgrep is needed for content search.
    if tool == "grep":
        (tmp_path / "rg").symlink_to(shutil.which("rg"))
    (tmp_path / "bst").symlink_to("/bin/false")
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("BST_CAS_DIRECTORY", str(cas.directory))
    monkeypatch.setattr(subprocess, "call", lambda *a, **k: pytest.fail("unexpected CLI subprocess"))
    assert legacy_main(["--cas-index", str(tmp_path / "a.db"), *legacy, "product.bst"]) == expected
    previous = capsys.readouterr()
    assert target.main(["--cas-index", str(tmp_path / "b.db"), *canonical, "product.bst"]) == expected
    assert previous == capsys.readouterr()
    if "find" in legacy and "data*.txt" in legacy:
        assert json.loads(previous.out.splitlines()[0])["path"] == "/data.txt"


def test_legacy_missing_blob_stays_incomplete(cas, database, project, monkeypatch, capsys):
    from bst_tools.blame import cli as blame
    from bst_tools.cas.cli import main

    monkeypatch.setattr(blame, "Project", project)
    cas.path(project.roots["one.bst"]).unlink()
    args = ["--cas-directory", str(cas.directory), "--cas-index", str(database)]
    assert main([*args, "find", "data.txt", "product.bst", "--json"]) == 2
    result = capsys.readouterr()
    assert blame.main([*args, "--jsonl", "--glob", "*/data.txt", "product.bst"]) == 2
    assert result == capsys.readouterr()
    assert not json.loads(result.out)["coverage"]["complete"]

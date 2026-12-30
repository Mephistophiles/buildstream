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
"""Exercise public bst identities and real buildbox CAS with all consumers."""

import json
import os
import subprocess

import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("BST_CAS_TEST_LIVE") != "1", reason="Set BST_CAS_TEST_LIVE=1 with bst/buildbox, gcc and rg"
)


def test_real_buildstream_cas_shared_between_tools(tmp_path, monkeypatch, capsys):
    from bst_tools.diff.cli import main as diff
    from bst_tools.elf.cli import main as elf
    from bst_tools.blame.cli import main as blame
    from bst_tools.grep.cli import main as grep
    from bst_tools.tree.size import main as du
    from bst_tools.cas.index import Index

    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    project = tmp_path / "project"
    (project / "elements").mkdir(parents=True)
    (project / "project.conf").write_text(
        "name: cas-live\nmin-version: '2.0'\nelement-path: elements\nsandbox:\n  build-os: linux\n  build-arch: aarch64\n"
    )
    source = project / "source"
    source.mkdir()
    (source / "config.txt").write_text("needle\n")
    code = tmp_path / "demo.c"
    code.write_text("int answer(void) { return 42; }\n")
    subprocess.run(
        [
            "gcc",
            "-shared",
            "-nostdlib",
            "-fPIC",
            "-Wl,-soname,libdemo.so",
            str(code),
            "-o",
            str(source / "libdemo.so"),
        ],
        check=True,
        capture_output=True,
    )
    (source / "alias.so").symlink_to("libdemo.so")
    for name in ("one", "two"):
        (project / "elements" / (name + ".bst")).write_text("kind: import\nsources:\n- kind: local\n  path: source\n")
    (project / "elements" / "product.bst").write_text("kind: stack\ndepends:\n- one.bst\n- two.bst\n")
    subprocess.run(["bst", "-C", str(project), "build", "one.bst", "two.bst"], check=True, capture_output=True)
    cas = tmp_path / "cache" / "buildstream" / "cas"
    database = tmp_path / "shared.sqlite3"
    args = ["-C", str(project), "--cas-directory", str(cas), "--cas-index", str(database)]
    assert blame([*args, "--json", "--compare-content", "/config.txt", "product.bst"]) == 0
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert rows[0]["content_comparison"] == "identical"
    assert rows[-1]["coverage"]["cas_index"]["trees"] == 1
    assert rows[-1]["coverage"]["cas_index"]["identity_queries"] == 2
    assert grep([*args, "--in", "artifacts", "--deps", "run", "--json", "-g", "*.txt", "needle", "product.bst"]) == 0
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert rows[-1]["matched_files"] == 2 and rows[-1]["complete"]
    assert rows[-1]["cas_index"]["hits"] == 1
    for iteration in range(2):
        assert elf([*args, "--deps", "none", "--json", "--check", "one.bst"]) == 0
        report = json.loads(capsys.readouterr().out)
        assert report["coverage"]["complete"]
        assert report["files"][0]["elf"]["soname"] == "libdemo.so"
        if iteration:
            assert report["coverage"]["cas_index"]["analysis_misses"] == 0
            assert report["coverage"]["cas_index"]["analysis_hits"] == 2
    assert du([*args, "--format", "json", "product.bst"]) == 0
    report = json.loads(capsys.readouterr().out)
    expected = (source / "libdemo.so").stat().st_size + 7
    assert report["total"]["file_bytes"] == expected * 2
    assert report["total"]["content_unique_bytes"] == expected
    assert diff([*args, "--format", "json", "--check", "one.bst", "two.bst"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert not report["may_fetch"] and not report["changes"]
    assert [p["element"] for p in report["providers"]] == ["one.bst", "two.bst"]
    assert report["providers"][0]["tree"] == report["providers"][1]["tree"]
    with Index(cas, database) as index:
        assert index.stats()["trees"] == 1
        assert index.stats()["analyses"] == 2

    from bst_tools.cas.cli import main as cas_cli
    assert grep(["-C", str(project), "--checkout", "--json", "needle", "one.bst"]) == 0
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert rows[-1]["may_fetch"] and rows[-1]["matched_files"] == 1
    assert diff(["-C", str(project), "--check", "--format", "json", "one.bst", "two.bst"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["may_fetch"] and not report["changes"]
    # Compare legacy and standalone commands on warm, auto-discovered CAS trees.
    shared = ["--cas-index", str(database)]
    for alias, standalone, defaults, query in (
        ("blame", blame, ["--cas"], ["config.txt", "product.bst"]),
        ("find", blame, ["--cas", "--glob"], ["config.txt", "product.bst"]),
        ("grep", grep, ["--in", "artifacts"], ["needle", "one.bst"]),
        ("elf", elf, ["--cas"], ["one.bst"]),
    ):
        options = ["-C", str(project), "--json"]
        assert cas_cli([*shared, alias, *options, *query]) == 0
        actual = capsys.readouterr()
        if alias == "find":
            query = ["*/config.txt", "product.bst"]
        assert standalone([*shared, *defaults, *options, *query]) == 0
        assert capsys.readouterr() == actual
    scan_database = tmp_path / "whole-cache.sqlite3"
    assert cas_cli(["--cas-index", str(scan_database), "index-cache", "--json"]) == 0
    scan = json.loads(capsys.readouterr().out)
    assert scan["complete"] and scan["refs"] >= 2 and scan["indexed_trees"] == 1
    assert cas_cli(["--cas-index", str(scan_database), "find", "libdemo.so", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["entries"][0]["path"] == "/libdemo.so"

    assert cas_cli(["--cas-index", str(scan_database), "explore", "--json"]) == 0
    retained = json.loads(capsys.readouterr().out)
    assert retained["complete"] and retained["packages"] == 2
    assert retained["unique_bytes"] == retained["shared_bytes"] == expected
    assert all(row["keys"] == row["variants"] == 1 and not row["exclusive_bytes"] for row in retained["rows"])

    from bst_tools.cas.benchmark import measure
    from bst_tools.core.project import Project

    adapter = Project(project)
    keys = {
        r["name"].strip(): r["full-key"].strip() for r in adapter.report(["one.bst", "two.bst"], ("name", "full-key"))
    }
    benchmark = measure(adapter, cas, keys)
    print(json.dumps(benchmark, sort_keys=True))
    assert benchmark["equivalent"]
    assert [row["identity_queries"] for row in benchmark["measurements"]] == [4, 4, 2, 2]

    # A changed element must introduce a new digest without retaining a stale
    # owner binding. Existing content analyses remain reusable.
    (source / "config.txt").write_text("changed\n")
    subprocess.run(["bst", "-C", str(project), "build", "one.bst"], check=True, capture_output=True)
    assert grep([*args, "--in", "artifacts", "--json", "needle", "one.bst"]) == 1
    assert json.loads(capsys.readouterr().out.splitlines()[-1])["complete"]
    with Index(cas, database) as index:
        assert index.stats()["trees"] == 2


def test_pressure_after_manual_cleanup_and_rebuild(tmp_path, monkeypatch):
    """Use actual scheduler keys and refs, then replay after moving the entire cache."""
    cache = tmp_path / "cache"
    config = tmp_path / "config"
    config.mkdir()
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config))
    monkeypatch.delenv("BST_CAS_DIRECTORY", raising=False)
    monkeypatch.delenv("BST_CAS_INDEX", raising=False)
    (config / "buildstream.conf").write_text("logging:\n  key-length: 64\n")
    (tmp_path / "project.conf").write_text(
        "name: example\nmin-version: '2.0'\nelement-path: elements\nsandbox:\n  build-os: linux\n  build-arch: aarch64\n"
    )
    elements = tmp_path / "elements"
    elements.mkdir()
    for name in ("lib", "llvm"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "payload").write_text(name)
        (elements / (name + ".bst")).write_text(f"kind: import\nsources:\n- kind: local\n  path: {name}\n")

    def run(*command):
        result = subprocess.run(command, cwd=tmp_path, text=True, capture_output=True, timeout=120)
        assert result.returncode == 0, (command, result.stderr, result.stdout)
        return result.stdout

    def observe(seq):
        path = f"{seq}.jsonl"
        run("bst-cas", "explore", "--worker", "ci", "--sequence", str(seq), "--observation", path)
        return path

    run("bst", "--strict", "build", "lib.bst")
    observations = [observe(1)]
    runs = []
    for i, target in enumerate(("llvm.bst", "lib.bst"), 1):
        snapshot = f"pre{i}.json"
        log = str(tmp_path / f"build{i}.log")
        run("bst-snapshot", target, "--cache-state", "-o", snapshot)
        run("bst", "--strict", "--log-file", log, "build", "--deps", "run", target)
        if i == 1:
            run("bst", "artifact", "delete", "lib.bst")
        observations.append(observe(i + 1))
        runs.append({"from_sequence": i, "to_sequence": i + 1, "snapshot": snapshot, "log": log})

    manifest = {
        "format_version": 1,
        "worker": "ci",
        "project": "example",
        "artifacts": {"llvm.bst": "example/llvm", "lib.bst": "example/lib"},
        "observations": observations,
        "runs": runs,
    }
    (tmp_path / "pressure.json").write_text(json.dumps(manifest))
    cache.rename(tmp_path / "offline-cache")
    report = json.loads(run("bst-cache-audit", "--pressure", "pressure.json", "--json"))
    pressure = report["pressure"]
    assert pressure["summary"]["builds"] == 2 and pressure["summary"]["rebuilds"] == 1, report
    (loss,) = pressure["intervals"][0]["losses"]
    assert loss["element"] == "lib.bst" and loss["event"] == "2.1"
    assert loss["rebuild_seconds"] == report["runs"][1]["jobs"][0]["seconds"]
    assert pressure["causation"] == "unknown"

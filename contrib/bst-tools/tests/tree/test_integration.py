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
"""Live CLI contract test; Linux BuildStream wheels include buildbox-casd."""

import os
from pathlib import Path

import pytest

from bst_tools.tree.adapter import capture
from bst_tools.tree.diff import compare
from bst_tools.tree.model import read_snapshot, write_snapshot
from bst_tools.tree.inspection import ProjectInspector, preview_file


@pytest.mark.skipif(
    os.environ.get("BST_TREE_TEST_LIVE") != "1", reason="Set BST_TREE_TEST_LIVE=1 with bst/buildbox installed"
)
def test_live_buildstream(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    project = tmp_path / "project"
    elements = project / "elements"
    elements.mkdir(parents=True)
    # Fix the target platform: BuildStream 2.8.0 does not recognize Darwin's
    # 'arm64' host spelling, and these fixtures never execute target binaries.
    (project / "project.conf").write_text(
        "name: tree-test\nmin-version: '2.0'\nelement-path: elements\n"
        "sandbox:\n  build-os: linux\n  build-arch: aarch64\n"
    )
    (elements / "app.bst").write_text("kind: manual\ndepends:\n- lib.bst\n")
    (elements / "lib.bst").write_text("kind: stack\n")
    old = capture(["app.bst"], directory=project)
    assert old.metadata["project"] == "tree-test"
    assert old.targets == ["app.bst"]
    assert set(old.nodes) == {"app.bst", "lib.bst"}
    assert old.edges["app.bst", "lib.bst"] == {"build", "run"}
    write_snapshot(old, tmp_path / "before.json")
    assert read_snapshot(tmp_path / "before.json").as_dict() == old.as_dict()
    (elements / "app.bst").write_text("kind: manual\nbuild-depends:\n- lib.bst\n")
    new = capture(["app.bst"], directory=project)
    assert compare(old, new)["summary"]["edges_modified"] == 1

    # Inspect through the installed public CLI, including workspace display format.
    (project / "source").mkdir()
    (project / "source" / "main.c").write_text("int main() {}\n")
    (elements / "code.bst").write_text(
        "kind: manual\nsources:\n- kind: local\n  path: source\n" "config:\n  build-commands:\n  - echo hello\n"
    )
    inspector = ProjectInspector(project)
    assert "echo hello" in inspector.load("code.bst", "build").text
    assert inspector.load("code.bst", "sources").workspace is None
    checkout = inspector.checkout_sources("code.bst")
    checked_out_source = next(checkout.workspace.rglob("main.c"))
    assert preview_file(checkout.workspace, checked_out_source) == "int main() {}\n"
    inspector.cancel()

    assert not checkout.workspace.parent.exists()
    inspector = ProjectInspector(project)
    workspace = tmp_path / "workspace"
    inspector.execute(["workspace", "open", "--directory", str(workspace), "--", "code.bst"])
    result = inspector.load("code.bst", "sources")
    assert result.workspace == workspace.resolve()
    assert preview_file(workspace, workspace / "main.c") == "int main() {}\n"
    with pytest.raises(ValueError):
        inspector.load("code.bst", "artifacts")

    # Import elements produce a real cached artifact without running a shell or
    # requiring a Linux build sandbox, so this also exercises macOS installations.
    (elements / "import.bst").write_text("kind: import\nsources:\n- kind: local\n  path: source\n")
    from bst_tools.tree.build_history import read_history
    from bst_tools.tree.build_history_cli import main as collect
    from bst_tools.tree.build_log import compare_log, read_log
    from bst_tools.tree.build_timing import analyze_runs
    from bst_tools.tree.cache_audit import audit
    from bst_tools.tree.plan import plan

    before_build = capture(["import.bst"], project, cache_state=True)
    predicted = plan(before_build)
    assert predicted["complete"] and predicted["build"] == ["import.bst"], predicted
    log = tmp_path / "build.log"
    timings = tmp_path / "timings.json"
    timing_config = Path(__file__).resolve().parents[2] / "examples" / "timing.conf"
    inspector.execute(["--config", str(timing_config), "--log-file", str(log), "build", "--", "import.bst"])
    assert collect([str(log), "-o", str(timings)]) == 0
    assert [row["element"] for row in read_history(timings)] == ["import.bst"], log.read_text()
    scoped = tmp_path / "scoped.json"
    pre = tmp_path / "pre.json"
    write_snapshot(before_build, pre)
    assert collect([str(log), "--snapshot", str(pre), "-o", str(scoped)]) == 0
    assert plan(before_build, history=read_history(scoped))["estimate"]["covered"] == 1
    actual = compare_log(predicted, read_log(log))
    assert actual["consistent"], (actual, log.read_text())
    before_path = tmp_path / "before-build.json"
    write_snapshot(before_build, before_path)
    with monkeypatch.context() as isolated:
        isolated.setenv("XDG_CACHE_HOME", str(tmp_path / "timing-cache"))
        second_log = tmp_path / "second.log"
        second_path = tmp_path / "second.json"
        write_snapshot(capture(["import.bst"], project, cache_state=True), second_path)
        inspector.execute(["--config", str(timing_config), "--log-file", str(second_log), "build", "--", "import.bst"])
        first, second = analyze_runs([(before_path, log), (second_path, second_log)])["runs"]
        assert first["timeline"] is not None, (first, log.read_text())
        assert first["timeline"]["peak_builders"] == 1
        assert second["predicted"]["seconds"] == first["observed"]["seconds"]
        assert second["rerun"]["previous_run"] == 1
    after_build = capture(["import.bst"], project, cache_state=True)
    warm = plan(after_build, history=read_history(timings))
    assert warm["cached"] == ["import.bst"] and warm["estimate"]["serial_seconds"] == 0
    assert plan(after_build, cold=True)["build"] == predicted["build"]
    assert plan(before_build)["build"] == predicted["build"]
    contents = inspector.load("import.bst", "artifacts")
    assert "main.c" in contents.text
    assert [entry.path for entry in contents.artifacts] == ["main.c"]
    assert "reg" in contents.artifacts[0].details
    assert inspector.preview_artifact("import.bst", "main.c") == "int main() {}\n"
    assert inspector.preview_artifact("import.bst", "main.c", limit=4).startswith("int ")
    inspector.cancel()

    from buildstream._cas.casserver import create_server

    # Serve a real artifact on loopback, then pull it into a fresh local cache.
    # Private server APIs are used only in this opt-in integration test.
    remote = tmp_path / "remote"
    remote.mkdir()
    with create_server(str(remote), enable_push=True, quota=None, index_only=False) as server:
        port = server.add_insecure_port("127.0.0.1:0")
        server.start()
        try:
            inspector = ProjectInspector(project)
            url = f"http://127.0.0.1:{port}"
            inspector.execute(["artifact", "push", "--artifact-remote", url, "--", "import.bst"])
            monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "fresh-cache"))
            config = tmp_path / "config" / "buildstream.conf"
            config.parent.mkdir(exist_ok=True)
            config.write_text(f"logging:\n  key-length: 64\nartifacts:\n  servers:\n  - url: {url}\n")
            with pytest.raises(ValueError):
                inspector.load("import.bst", "artifacts")
            pulled = inspector.pull_artifact("import.bst")
            assert "Artifact pull completed" in pulled.text
            assert [entry.path for entry in pulled.artifacts] == ["main.c"]
            assert inspector.preview_artifact("import.bst", "main.c") == "int main() {}\n"
            inspector.cancel()

            # An empty local cache needs both targets. The remote provides one.
            monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "mixed-cache"))
            (project / "local-only").mkdir()
            (project / "local-only" / "data").write_text("extra file")
            (elements / "extra.bst").write_text("kind: import\nsources:\n- kind: local\n  path: local-only\n")
            targets = ["import.bst", "extra.bst"]
            pre_mixed = capture(targets, project, cache_state=True)
            prediction = plan(pre_mixed)
            assert set(prediction["build"]) == set(targets)
            mixed = tmp_path / "mixed.log"
            inspector = ProjectInspector(project)
            inspector.execute(["--log-file", str(mixed), "build", "--", *targets])
            actual = compare_log(prediction, read_log(mixed))
            assert actual["session"] == "success", mixed.read_text()
            assert actual["pulled"] == ["import.bst"], mixed.read_text()
            assert actual["matched"] == ["extra.bst"] and not actual["skipped"], actual
            pre_warm = capture(targets, project, cache_state=True)
            warm_plan = plan(pre_warm)
            warm_log = tmp_path / "warm.log"
            inspector.execute(["--log-file", str(warm_log), "build", "--", *targets])
            warm = compare_log(warm_plan, read_log(warm_log))
            assert warm["consistent"] and not warm["elements"], warm_log.read_text()
            inspector.cancel()

            # An isolated cache builds the same local-only artifact a second time.
            monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "empty-cache"))
            pre_repeat = capture(["extra.bst"], project, cache_state=True)
            repeated = tmp_path / "repeated.log"
            inspector = ProjectInspector(project)
            inspector.execute(["--log-file", str(repeated), "build", "--", "extra.bst"])
            inspector.cancel()
            pairs = []
            for snapshot, logfile in ((pre_mixed, mixed), (pre_warm, warm_log), (pre_repeat, repeated)):
                path = logfile.with_suffix(".json")
                write_snapshot(snapshot, path)
                pairs.append((path, logfile))
            profile = analyze_runs(pairs)
            assert profile["complete"], profile
            assert profile["runs"][0]["pulls"] == 1
            assert profile["runs"][1]["observed"]["seconds"] == 0
            assert profile["runs"][2]["predicted"] is not None
            report = audit(pairs, explain="extra.bst")
            assert report["summary"]["pulls"] == 1
            assert report["summary"]["planned_cached"] == 2
            assert report["summary"]["full_repeats"] == 1, (report, repeated.read_text())
            assert report["ranking"][0]["element"] == "extra.bst"
        finally:
            server.stop(0).wait()


@pytest.mark.skipif(
    os.environ.get("BST_TREE_TEST_LIVE") != "1", reason="Set BST_TREE_TEST_LIVE=1 with bst/buildbox installed"
)
def test_live_detailed_snapshots(tmp_path, monkeypatch):
    from bst_tools.tree.explain import analyze
    from bst_tools.tree.optimize import optimize
    from bst_tools.tree.trends import trends

    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    elements = tmp_path / "project" / "elements"
    elements.mkdir(parents=True)
    (elements.parent / "project.conf").write_text(
        "name: explain-test\nmin-version: '2.0'\nelement-path: elements\n"
        "sandbox:\n  build-os: linux\n  build-arch: aarch64\n"
    )
    (elements / "app.bst").write_text("kind: manual\nbuild-depends:\n- tool.bst\n")
    tool = elements / "tool.bst"
    template = "kind: manual\nvariables:\n  flags: '{}'\nenvironment:\n  CFLAGS: '%{{flags}}'\nconfig:\n  build-commands:\n  - echo %{{flags}}\n"
    tool.write_text(template.format("-O2"))
    old = capture(["app.bst"], elements.parent, detailed=True)
    tool.write_text(template.format("-O3"))
    new = capture(["app.bst"], elements.parent, detailed=True)
    assert old.details["tool.bst"]["env"]["CFLAGS"] == "-O2"
    assert new.details["tool.bst"]["config"]["build-commands"] == ["echo -O3"]
    result = {r["name"]: r for r in analyze(old, new)["records"]}
    assert result["tool.bst"]["category"] == "local"
    assert result["app.bst"]["category"] == "dependency"
    predicted = optimize(old, explain="tool.bst")["explanation"]["elements"]
    assert predicted == sorted(n for n in old.nodes if old.nodes[n]["key"] != new.nodes[n]["key"])
    path = tmp_path / "detailed.json"
    write_snapshot(new, path)
    assert read_snapshot(path).as_dict() == new.as_dict()
    baseline = tmp_path / "baseline.json"
    write_snapshot(old, baseline)
    series = trends([baseline, path, baseline], explain="tool.bst", remove_roles=[("app.bst", "tool.bst", "build")])
    assert series["rebuilds"][0]["changes"] == 2
    assert series["build_roles"][0]["count"] == 2
    for interval in series["intervals"]:
        assert interval["explanation"]["elements"] == predicted
        assert interval["avoided"]["elements"] == predicted


@pytest.mark.skipif(
    os.environ.get("BST_TREE_TEST_LIVE") != "1", reason="Set BST_TREE_TEST_LIVE=1 with bst/buildbox installed"
)
def test_live_semantic_reachability(tmp_path, monkeypatch, capsys):
    import json

    from bst_tools.tree.impact import compare_impact, removal_impact
    from bst_tools.tree.impact_cli import main as impact
    from bst_tools.tree.optimize import main as optimize
    from bst_tools.tree.semantic import SemanticDiff, has_semantic_changes

    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    project = tmp_path / "project"
    elements = project / "elements"
    elements.mkdir(parents=True)
    (project / "project.conf").write_text(
        "name: semantic-test\nmin-version: '2.0'\nelement-path: elements\n"
        "sandbox:\n  build-os: linux\n  build-arch: aarch64\n"
    )
    (elements / "lib.bst").write_text("kind: manual\n")
    (elements / "other.bst").write_text("kind: manual\nruntime-depends:\n- lib.bst\n")
    (elements / "mid.bst").write_text("kind: manual\nruntime-depends:\n- lib.bst\n")
    app = elements / "app.bst"
    app.write_text("kind: manual\nruntime-depends:\n- lib.bst\n- mid.bst\n")
    targets = ["app.bst", "other.bst"]
    old = capture(targets, project)
    original = {p: p.read_bytes() for p in (project / "project.conf", *elements.glob("*.bst"))}
    assert impact([*targets, "-C", str(project), "--remove-edge", "app.bst", "lib.bst", "--format", "json"]) == 0
    edge_cut = json.loads(capsys.readouterr().out)
    assert optimize([*targets, "-C", str(project), "--remove-role", "app.bst", "lib.bst", "run",
                     "--format", "json", "--check"]) == 1
    costs = json.loads(capsys.readouterr().out)
    assert costs["redundant"][0]["alternative"] == ["app.bst", "mid.bst", "lib.bst"]
    assert costs["scenario"]["avoided"]["elements"] == []
    assert all(p.read_bytes() == contents for p, contents in original.items())
    app.write_text("kind: manual\nruntime-depends:\n- mid.bst\n")
    retained = capture(targets, project)
    assert costs["scenario"]["after"]["count"] == len(retained.nodes)

    def scoped_results(report):
        return {row["target"]: row["scopes"] for row in report["targets"]}

    assert scoped_results(edge_cut) == scoped_results(compare_impact(old, retained))
    comparison = SemanticDiff(old, retained)
    assert comparison.changes("app.bst") == [{"name": "lib.bst", "change": "retained", "old": ["run"], "new": ["run"]}]
    assert not has_semantic_changes(comparison.report())
    (elements / "mid.bst").write_text("kind: manual\n")
    without_mid_dependency = capture(targets, project)
    removed = SemanticDiff(retained, without_mid_dependency)
    assert removed.changes("app.bst")[0]["change"] == "removed"
    assert removed.changes("other.bst") == []

    # Removing mid cuts all incident edges. No other consumer of lib loses it.
    node_cut = removal_impact(retained, remove=["mid.bst"])
    app.write_text("kind: manual\n")
    actual = compare_impact(retained, capture(targets, project))
    assert scoped_results(node_cut) == scoped_results(actual)


@pytest.mark.skipif(
    os.environ.get("BST_TREE_TEST_LIVE") != "1", reason="Set BST_TREE_TEST_LIVE=1 with bst/buildbox installed"
)
def test_live_headless_artifact_inspection(tmp_path, monkeypatch, capsys):

    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    project = tmp_path / "project"
    elements = project / "elements"
    elements.mkdir(parents=True)
    (project / "project.conf").write_text(
        "name: artifact-test\nmin-version: '2.0'\nelement-path: elements\n"
        "sandbox:\n  build-os: linux\n  build-arch: aarch64\n"
    )
    source = project / "source"
    source.mkdir()
    config = source / "config"
    config.write_text("old\n")
    config.chmod(0o644)
    (source / "link").symlink_to("config")
    (elements / "import.bst").write_text("kind: import\nsources:\n- kind: local\n  path: source\n")
    inspector = ProjectInspector(project)
    try:
        inspector.execute(["build", "--", "import.bst"])
        key = inspector.execute(["show", "--deps", "none", "--format", "%{full-key}", "--", "import.bst"]).strip()
        assert len(key) == 64, key
        old_ref = "artifact-test/import/" + key
        config.write_text("new\n")
        config.chmod(0o755)
        (source / "link").unlink()
        (source / "link").symlink_to("missing")
        (source / "added").write_text("new file\n")
        inspector.execute(["build", "--", "import.bst"])
        # Exercise the installed public CLI contract through every headless query.
        from bst_tools.tree.headless import query_main
        from bst_tools.tree.headless_inspection import main_artifact_files, main_inputs, main_source_files
        from bst_tools.tree.size import main as size_main
        import json

        (elements / "app.bst").write_text("kind: manual\nruntime-depends:\n- import.bst\n")
        for command, arguments in (
            ("tree", ["app.bst"]),
            ("rdeps", ["import.bst", "app.bst"]),
            ("paths", ["import.bst", "app.bst"]),
        ):
            capsys.readouterr()
            assert query_main(command, [*arguments, "-C", str(project), "--format", "json"]) == 0
            report = json.loads(capsys.readouterr().out)
            assert report["query"] == command
            if command == "rdeps":
                assert report["consumers"] == ["app.bst"]
            elif command == "paths":
                assert report["paths"][0]["nodes"] == ["app.bst", "import.bst"]
        assert main_inputs(["import.bst", "-C", str(project), "--format", "json"]) == 0
        assert "config" in json.loads(capsys.readouterr().out)["details"]
        assert (
            main_source_files(
                [
                    "import.bst",
                    "-C",
                    str(project),
                    "--checkout",
                    "--files",
                    "--path",
                    "import/config",
                    "--format",
                    "json",
                ]
            )
            == 0
        )
        sources = json.loads(capsys.readouterr().out)
        assert sources["origin"] == "checkout"
        assert sources["preview"]["text"] == "new\n"
        assert "import/config" in [f["path"] for f in sources["files"]]
        assert (
            main_artifact_files(
                [
                    "import.bst",
                    "-C",
                    str(project),
                    "--path",
                    "config",
                    "--format",
                    "json",
                ]
            )
            == 0
        )
        artifact = json.loads(capsys.readouterr().out)
        assert artifact["preview"]["text"] == "new\n" and artifact["pulled"] is False
        assert size_main(["import.bst", "-C", str(project), "--format", "json"]) == 0
        sizes = json.loads(capsys.readouterr().out)
        assert sizes["coverage"]["complete"] and sizes["total"]["file_bytes"] == 13
    finally:
        inspector.cancel()


@pytest.mark.skipif(
    os.environ.get("BST_TREE_TEST_LIVE") != "1", reason="Set BST_TREE_TEST_LIVE=1 with bst/buildbox installed"
)
def test_live_point_to_point_path(tmp_path, monkeypatch, capsys):
    import json

    from bst_tools.tree.headless import main_path, main_print
    from bst_tools.tree.lint import main as lint

    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    elements = tmp_path / "elements"
    elements.mkdir()
    (tmp_path / "project.conf").write_text("name: path-test\nmin-version: '2.0'\nelement-path: elements\n")
    (elements / "app.bst").write_text("kind: stack\ndepends:\n- mid.bst\n")
    (elements / "mid.bst").write_text("kind: stack\ndepends:\n- lib.bst\n")
    (elements / "lib.bst").write_text("kind: stack\n")
    assert main_path(["app.bst", "lib.bst", "-C", str(tmp_path)]) == 0
    assert capsys.readouterr().out.strip() == "app.bst -> mid.bst -> lib.bst"
    assert main_path(["lib.bst", "app.bst", "-C", str(tmp_path)]) == 1
    assert "No paths" in capsys.readouterr().out

    assert main_print(["app.bst", "-C", str(tmp_path), "--match", "lib", "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["matches"] == ["lib.bst"]
    policy = tmp_path / "lint.yml"
    policy.write_text("version: 1\nrules: [{id: example, type: forbidden-dependency, match: [lib.bst]}]\n")
    assert lint(["app.bst", "-C", str(tmp_path), "--config", str(policy), "--format", "json"]) == 1
    assert json.loads(capsys.readouterr().out)["findings"][0]["path"] == ["app.bst", "mid.bst", "lib.bst"]

    baseline = tmp_path / "baseline.json"
    write_snapshot(capture(["app.bst"], tmp_path), baseline)
    args = ["app.bst", "-C", str(tmp_path), "--config", str(policy), "--baseline", str(baseline), "--format", "json"]
    assert lint(args) == 0
    assert len(json.loads(capsys.readouterr().out)["baseline"]["existing"]) == 1
    (elements / "mid.bst").write_text("kind: manual\n")
    assert lint(args) == 0
    assert len(json.loads(capsys.readouterr().out)["baseline"]["resolved"]) == 1


@pytest.mark.skipif(
    os.environ.get("BST_TREE_TEST_LIVE") != "1", reason="Set BST_TREE_TEST_LIVE=1 with bst/buildbox installed"
)
def test_live_combined_suggestions(tmp_path, monkeypatch):
    from bst_tools.tree.impact import simulate
    from bst_tools.tree.optimize import optimize
    from bst_tools.tree.plan import plan
    from bst_tools.tree.traversal import walk

    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    project = tmp_path / "project"
    elements = project / "elements"
    elements.mkdir(parents=True)
    (project / "project.conf").write_text(
        "name: simplify-test\nmin-version: '2.0'\nelement-path: elements\n"
        "sandbox:\n  build-os: linux\n  build-arch: aarch64\n"
    )
    for name in ("lib", "base"):
        (elements / f"{name}.bst").write_text("kind: manual\n")
    (elements / "tool.bst").write_text("kind: manual\nruntime-depends:\n- lib.bst\n")
    (elements / "compiler.bst").write_text("kind: manual\nruntime-depends:\n- base.bst\n")
    app = elements / "app.bst"
    app.write_text("kind: manual\ndepends:\n- tool.bst\n- lib.bst\n- base.bst\nbuild-depends:\n- compiler.bst\n")
    original = capture(["app.bst"], project)
    times = [{"element": name, "seconds": 2} for name in original.nodes]

    def verify(before, options, expected_yaml):
        files = {path: path.read_bytes() for path in (project / "project.conf", *elements.glob("*.bst"))}
        report = optimize(before, **options, history=times, jobs=2)
        assert all(path.read_bytes() == data for path, data in files.items())
        edits = report["suggestions"]["edits"]
        assert len(edits) == 2
        roles = [(e["from"], e["to"], role) for e in edits for role in e["removed_roles"]]
        simulated = simulate(before, remove_roles=roles)
        # Only the fixture writes YAML. Check the batch against a fresh bst show.
        app.write_text(expected_yaml)
        actual = capture(before.targets, project)
        edges = {}
        states = walk(simulated.adjacency(), simulated.targets, edges=edges)
        assert edges == actual.edges
        assert {name for name, _ in states} == actual.nodes.keys()
        for scope in ("build", "run"):
            assert simulated.scoped(scope).edges == actual.scoped(scope).edges
        expected = plan(actual, cold=True, history=times, jobs=2)
        scenario = report["scenario"]
        assert scenario["avoided"]["elements"] == sorted(before.nodes.keys() - actual.nodes.keys())
        assert scenario["after"]["count"] == len(expected["build"])
        for field in ("serial_seconds", "critical_path_seconds", "scheduled_seconds"):
            assert scenario["after"][field] == expected["estimate"][field]
        return actual

    simplified = verify(
        original,
        {"suggest": True},
        "kind: manual\ndepends:\n- tool.bst\nruntime-depends:\n- base.bst\nbuild-depends:\n- compiler.bst\n",
    )
    assert simplified.nodes.keys() == original.nodes.keys()
    reviewed = verify(
        simplified,
        {"suggest_build": "app.bst"},
        "kind: manual\nruntime-depends:\n- tool.bst\n- base.bst\n",
    )
    assert simplified.nodes.keys() - reviewed.nodes.keys() == {"compiler.bst"}

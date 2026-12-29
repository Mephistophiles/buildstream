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
import os
from pathlib import Path
import subprocess
import sys

import pytest

from bst_tools.tree.headless_inspection import main_artifact_files, main_inputs, main_source_files
from bst_tools.tree.snapshot import main as snapshot_main
from bst_tools.core.process import CliRunner
from bst_tools.tree.headless import main_chains, main_path, main_print, query_graph, query_main, render_graph
from bst_tools.tree.model import Graph, write_snapshot
from bst_tools.core.process import Execution
from bst_tools.tree.inspection import ArtifactEntry, Inspection


def graph():
    names = ("app", "tool", "mid", "lib", "bootstrap", "other")
    return Graph(
        ["app", "other"],
        {n: {"kind": "manual", "key": None, "source_info": None, "workspace": False} for n in names},
        {
            ("app", "tool"): frozenset(["build"]),
            ("app", "mid"): frozenset(["run"]),
            ("mid", "lib"): frozenset(["run"]),
            ("tool", "lib"): frozenset(["run"]),
            ("tool", "bootstrap"): frozenset(["build"]),
        },
        {},
    )


def test_graph_scopes_shortest_paths_reverse_and_direct():
    g = graph()
    run = query_graph(g, "tree", scope="run")["graph"]
    assert set(run["nodes"]) == {"app", "other", "mid", "lib"}
    build = query_graph(g, "tree", scope="build")["graph"]
    assert set(build["nodes"]) == {"app", "other", "tool", "lib"}
    paths = query_graph(g, "paths", element="lib")["paths"]
    assert len(paths) == 1 and paths[0]["nodes"] == ["app", "mid", "lib"]
    assert paths[0]["edges"][0]["types"] == ["run"]
    reverse = query_graph(g, "rdeps", element="lib")
    assert reverse["consumers"] == ["app", "mid", "tool"]
    assert {e["from"] for e in reverse["graph"]["edges"]} == {"app", "mid", "tool"}
    # Direct rdeps contains only edges to the queried element, even if two
    # immediate consumers also depend on each other.
    g.edges["mid", "tool"] = frozenset(["run"])
    direct = query_graph(g, "rdeps", element="lib", direct=True)
    assert direct["consumers"] == ["mid", "tool"]
    assert all(e["to"] == "lib" for e in direct["graph"]["edges"])
    absent = query_graph(g, "rdeps", element="bootstrap", scope="run")
    assert absent["in_scope"] is False and absent["consumers"] == []
    assert query_graph(g, "paths", element="bootstrap", scope="build")["paths"] == []


def test_filtered_tree_keeps_context_cycles_are_bounded():
    g = graph()
    g.edges["lib", "app"] = frozenset(["run"])
    result = query_graph(g, "tree", match="LiB")
    assert result["matches"] == ["lib"]
    assert set(result["graph"]["nodes"]) == {"app", "mid", "tool", "lib"}
    text = render_graph(result)
    assert "already shown" in text and len(text.splitlines()) < 15
    assert "No matching" in render_graph(query_graph(g, "tree", match="absent"))
    assert "No consumers" in render_graph(query_graph(g, "rdeps", element="other"))
    with pytest.raises(ValueError, match="absent"):
        query_graph(g, "paths", element="missing")


@pytest.mark.parametrize("command,extra", [("tree", []), ("rdeps", ["lib"]), ("paths", ["lib"])])
def test_offline_cli_json_and_text(tmp_path, capsys, command, extra):
    path = tmp_path / "snapshot.json"
    write_snapshot(graph(), path)
    assert query_main(command, [*extra, "--snapshot", str(path), "--format", "json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["query"] == command and report["format_version"] == 1
    assert query_main(command, [*extra, "--snapshot", str(path)]) == 0
    assert "lib" in capsys.readouterr().out
    assert query_main(command, [*extra, "--snapshot", str(path), "app"]) == 2
    assert not capsys.readouterr().out
    assert query_main(command, [*extra]) == 2
    assert not capsys.readouterr().out


def test_live_capture_options_timeout_and_stderr_separation(monkeypatch, capsys):
    calls = []

    def capture(targets, directory, options, *, run):
        calls.append((targets, directory, options))
        run(["bst", "show"])
        return graph()

    monkeypatch.setattr("bst_tools.tree.headless.capture", capture)
    monkeypatch.setattr(
        "bst_tools.core.process.CommandRunner.__call__", lambda self, args, **kw: Execution(0, "data", "progress\n")
    )
    assert main_print(["app", "-C", "/project", "--option", "arch", "aarch64", "--format", "json"]) == 0
    captured = capsys.readouterr()
    assert calls == [(["app"], "/project", [["arch", "aarch64"]])]
    assert json.loads(captured.out)["graph"]["nodes"]
    assert captured.err == "progress\n"


@pytest.mark.parametrize(
    "result,message",
    [
        (Execution(1, "", "failure"), "failure"),
        (Execution(None, timed_out=True), "timed out"),
        (Execution(0, "partial", truncated=True), "output-limit"),
    ],
)
def test_bounded_runner_rejects_incomplete_results(monkeypatch, result, message):
    monkeypatch.setattr("bst_tools.core.process.CommandRunner.__call__", lambda self, args, **kw: result)
    runner = CliRunner()
    try:
        with pytest.raises(ValueError, match=message):
            runner(["bst"])
    finally:
        runner.cancel()


class Inspector:
    instances = []
    source_root = None

    def __init__(self, *args, **kwargs):
        self.cancelled = False
        self.calls = []
        self.__class__.instances.append(self)

    def show(self, name, fmt):
        self.calls.append(fmt)
        return {
            "%{config}": "build-commands: [echo hello]",
            "%{vars}": "flags: -O2",
            "%{env}": "CFLAGS: -O2",
            "%{public}": "bst: {}",
            "%{source-info}": "- kind: local\n  path: src\n",
            "%{workspace-dirs}": f"Workspace: {self.source_root}\n" if self.source_root else "",
        }[fmt]

    def load(self, name, section):
        self.calls.append("list")
        return Inspection("listing", artifacts=[ArtifactEntry("config", "regular 0644")])

    def pull_artifact(self, name):
        self.calls.append("pull")
        return self.load(name, "artifacts")

    def preview_artifact(self, name, path, limit, *, structured=False):
        self.calls.append((path, limit))
        return {"text": "hello", "binary": False, "truncated": False, "limit_bytes": limit}

    def checkout_sources(self, name):
        self.calls.append("checkout")
        return Inspection("checkout", workspace=self.source_root)

    def cancel(self):
        self.cancelled = True


@pytest.fixture
def inspector(monkeypatch):
    Inspector.instances = []
    Inspector.source_root = None
    monkeypatch.setattr("bst_tools.tree.headless_inspection.ProjectInspector", Inspector)
    return Inspector


def test_inspection_build_is_structured_and_cleans_up(inspector, capsys):
    assert main_inputs(["app", "--format", "json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["details"]["config"]["build-commands"] == ["echo hello"]
    assert data["details"]["vars"]["flags"] == "-O2"
    assert inspector.instances[0].cancelled


def test_source_inspection_explicit_checkout_and_hidden_files(tmp_path, inspector, capsys):
    assert main_source_files(["app", "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["origin"] == "unavailable"
    assert "checkout" not in inspector.instances[-1].calls
    assert main_source_files(["app", "--files"]) == 2
    assert "--checkout" in capsys.readouterr().err
    inspector.source_root = tmp_path
    (tmp_path / ".hidden").write_text("contents")
    (tmp_path / "link").symlink_to(".hidden")
    assert (
        main_source_files(
            [
                "app",
                "--files",
                "--checkout",
                "--path",
                ".hidden",
                "--limit",
                "4",
                "--format",
                "json",
            ]
        )
        == 0
    )
    data = json.loads(capsys.readouterr().out)
    assert data["origin"] == "checkout" and data["checkout_removed_on_exit"]
    assert [f["path"] for f in data["files"]] == [".hidden", "link"]
    assert data["preview"]["text"].startswith("cont") and data["preview"]["truncated"]
    assert main_source_files(["app", "--path", "link"]) == 2
    assert "symlinks" in capsys.readouterr().err
    assert inspector.instances[-1].cancelled


def test_artifact_inspection_explicit_pull_and_preview(inspector, capsys):
    assert main_artifact_files(["app", "--path", "config", "--format", "json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["files"][0]["path"] == "config" and data["preview"]["text"] == "hello"
    assert "pull" not in inspector.instances[-1].calls
    assert main_artifact_files(["app", "--pull"]) == 0
    assert "pull" in inspector.instances[-1].calls
    assert "pull completed" in capsys.readouterr().out


@pytest.mark.parametrize(
    "command,flags",
    [
        (main_inputs, ["--pull"]),
        (main_inputs, ["--checkout"]),
        (main_inputs, ["--files"]),
        (main_inputs, ["--path", "x"]),
        (main_source_files, ["--pull"]),
        (main_artifact_files, ["--checkout"]),
    ],
)
def test_invalid_inspection_flags_fail_before_commands(inspector, capsys, command, flags):
    with pytest.raises(SystemExit) as exc:
        command(["app", *flags])
    assert exc.value.code == 2
    assert not capsys.readouterr().out and not inspector.instances


@pytest.mark.parametrize("command,path", [(main_source_files, "../escape"), (main_artifact_files, "/absolute")])
def test_invalid_inspection_paths_fail_before_commands(inspector, capsys, command, path):
    assert command(["app", "--path", path]) == 2
    assert not capsys.readouterr().out and not inspector.instances


def test_headless_commands_never_import_textual_in_fresh_process(tmp_path):
    path = tmp_path / "graph.json"
    write_snapshot(graph(), path)
    source = Path(__file__).resolve().parents[2] / "src"
    script = """import importlib.abc,sys
class NoTUI(importlib.abc.MetaPathFinder):
    def find_spec(self,fullname,*args):
        if fullname.split('.')[0] == 'textual': raise AssertionError('Textual imported')
sys.meta_path.insert(0,NoTUI())
from bst_tools.tree.headless import main_print, main_rdeps, main_paths
from bst_tools.tree.headless_inspection import main_inputs
for command, args in ((main_print, []), (main_rdeps, ['lib']), (main_paths, ['lib'])):
    assert command([*args, '--snapshot', sys.argv[1], '--format', 'json']) == 0
main_inputs(['--help'])
"""
    # argparse's help raises SystemExit(0), also with Textual unavailable.
    result = subprocess.run(
        [sys.executable, "-c", script, str(path)],
        env={**os.environ, "PYTHONPATH": str(source)},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def test_snapshot_stdout_can_feed_headless_stdin(monkeypatch, capsys):
    import io

    monkeypatch.setattr("bst_tools.tree.snapshot.capture", lambda *args, **kwargs: graph())
    assert snapshot_main(["app", "-o", "-"]) == 0
    snapshot = capsys.readouterr().out
    assert Graph.from_dict(json.loads(snapshot)).targets == ["app", "other"]
    monkeypatch.setattr(sys, "stdin", io.StringIO(snapshot))
    assert main_print(["--snapshot", "-", "--scope", "build", "--format", "json"]) == 0
    assert "bootstrap" not in json.loads(capsys.readouterr().out)["graph"]["nodes"]


def test_real_inspector_checkout_is_removed_on_success_and_preview_error(tmp_path, monkeypatch, capsys, stub_bst):
    checkouts = []

    def command(self, arguments, **kwargs):
        if "%{source-info}" in arguments:
            return Execution(0, "[]\n")
        if "%{workspace-dirs}" in arguments:
            return Execution(0, "\n")
        if "checkout" in arguments:
            root = Path(arguments[arguments.index("--directory") + 1])
            root.mkdir()
            (root / ".hidden").write_text("content")
            (root / "build-import").write_text("#!/bin/sh\necho should-not-run\n")
            checkouts.append(root)
            return Execution(0)
        raise AssertionError(arguments)

    monkeypatch.setattr("bst_tools.core.process.CommandRunner.__call__", command)
    for path, expected in ((".hidden", 0), ("missing", 2)):
        assert main_source_files(["app", "--checkout", "--files", "--path", path, "--format", "json"]) == expected
        output = capsys.readouterr()
        assert not checkouts[-1].parent.exists()
        if expected == 0:
            data = json.loads(output.out)
            assert data["preview"]["text"] == "content"
            assert "build-import" in [f["path"] for f in data["files"]]
        else:
            assert not output.out and "missing" in output.err


@pytest.mark.parametrize(
    "content,limit,binary,truncated",
    [(b"abc", 3, False, False), (b"abcd", 3, False, True), (b"\x00x", 3, True, False)],
)
def test_structured_preview_flags(content, limit, binary, truncated):
    import io
    from bst_tools.tree.inspection import preview_stream

    result = preview_stream(io.BytesIO(content), limit, structured=True)
    assert result["binary"] is binary and result["truncated"] is truncated
    assert result["text"] == (None if binary else content[:limit].decode())


def test_corrupt_archive_preview_is_a_clean_error(inspector, monkeypatch, capsys):
    import tarfile

    def broken(*args, **kwargs):
        raise tarfile.ReadError("corrupt export")

    monkeypatch.setattr(inspector, "preview_artifact", broken)
    assert main_artifact_files(["app", "--path", "file", "--format", "json"]) == 2
    result = capsys.readouterr()
    assert not result.out and "corrupt export" in result.err
    assert inspector.instances[-1].cancelled


@pytest.mark.parametrize("command,element", [("tree", []), ("rdeps", ["lib"]), ("paths", ["lib"])])
def test_graph_options_may_precede_or_follow_live_targets(command, element, monkeypatch, capsys):
    calls = []

    def capture(targets, directory, options, **kwargs):
        calls.append((targets, directory, options))
        return graph()

    monkeypatch.setattr("bst_tools.tree.headless.capture", capture)
    assert (
        query_main(command, [*element, "-C", "/project", "app", "other", "--format", "json", "--option", "arch", "aarch64"])
        == 0
    )
    assert calls == [(["app", "other"], "/project", [["arch", "aarch64"]])]
    assert json.loads(capsys.readouterr().out)["query"] == command


def test_point_to_point_path_is_shortest_directed_and_cycle_safe():
    g = graph()
    g.edges["lib", "app"] = frozenset(["run"])
    report = query_graph(g, "path", source="tool", element="lib")
    assert report["paths"][0]["nodes"] == ["tool", "lib"]
    assert report["paths"][0]["edges"] == [{"from": "tool", "to": "lib", "types": ["run"]}]
    assert g.targets == ["app", "other"]
    assert query_graph(g, "path", source="lib", element="other")["paths"] == []
    assert query_graph(g, "path", source="tool", element="tool")["paths"][0]["nodes"] == ["tool"]
    assert query_graph(graph(), "path", source="lib", element="tool")["paths"] == []
    assert query_graph(graph(), "path", source="app", element="lib")["paths"][0]["nodes"] == ["app", "mid", "lib"]
    for source, destination in [("missing", "lib"), ("tool", "missing")]:
        with pytest.raises(ValueError, match="absent"):
            query_graph(g, "path", source=source, element=destination)


def test_path_scope_is_relative_to_source():
    g = graph()
    assert query_graph(g, "path", source="tool", element="bootstrap", scope="build")["paths"][0]["nodes"] == [
        "tool",
        "bootstrap",
    ]
    assert query_graph(g, "path", source="tool", element="bootstrap", scope="run")["paths"] == []
    assert query_graph(g, "path", source="tool", element="lib", scope="run")["paths"][0]["nodes"] == ["tool", "lib"]
    assert query_graph(g, "path", source="tool", element="lib", scope="build")["paths"] == []


def test_path_cli_snapshot_stdin_and_exit_codes(tmp_path, monkeypatch, capsys):
    import io

    path = tmp_path / "graph.json"
    write_snapshot(graph(), path)
    assert main_path(["tool", "--snapshot", str(path), "lib"]) == 0
    assert capsys.readouterr().out.strip() == "tool -> lib"
    assert main_path(["lib", "tool", "--snapshot", str(path)]) == 1
    assert "No paths" in capsys.readouterr().out
    assert main_path(["missing", "tool", "--snapshot", str(path)]) == 2
    assert "absent" in capsys.readouterr().err
    assert main_path(["tool", "lib", "--snapshot", str(path), "-C", "/project"]) == 2
    assert "cannot be combined" in capsys.readouterr().err
    monkeypatch.setattr(sys, "stdin", io.StringIO(path.read_text()))
    assert main_path(["tool", "lib", "--snapshot", "-", "--format", "json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["source"] == "tool" and report["element"] == "lib"
    assert report["paths"][0]["nodes"] == ["tool", "lib"]


def test_path_cli_live_capture(monkeypatch, capsys):
    calls = []

    def capture(targets, directory, options, *, run):
        calls.append((targets, directory, options, run.timeout))
        return graph()

    monkeypatch.setattr("bst_tools.tree.headless.capture", capture)
    assert main_path(["tool", "-C", "/project", "lib", "--option", "arch", "aarch64", "--timeout", "42"]) == 0
    assert calls == [(["tool", "lib"], "/project", [["arch", "aarch64"]], 42)]
    assert capsys.readouterr().out.strip() == "tool -> lib"


@pytest.mark.parametrize("flags,expected", [([], 300), (["--timeout", "42"], 42)])
def test_snapshot_timeout_reaches_capture(monkeypatch, capsys, flags, expected):
    def capture(*args, **kwargs):
        assert kwargs["timeout"] == expected
        return graph()

    monkeypatch.setattr("bst_tools.tree.snapshot.capture", capture)
    assert snapshot_main(["app", "-o", "-", *flags]) == 0
    assert json.loads(capsys.readouterr().out)["targets"]


def test_chains_enumerate_routes_and_bound_cycles():
    g = graph()
    g.edges["lib", "app"] = frozenset(["run"])
    result = query_graph(g, "chains", source="app", element="lib")
    assert [p["nodes"] for p in result["paths"]] == [["app", "mid", "lib"], ["app", "tool", "lib"]]
    assert not result["truncated"]
    limited = query_graph(g, "chains", source="app", element="lib", max_chains=1)
    assert len(limited["paths"]) == 1 and limited["truncated"]
    assert not query_graph(g, "chains", source="app", element="lib", max_chains=2)["truncated"]
    assert query_graph(g, "chains", source="app", element="app")["paths"][0]["nodes"] == ["app"]
    assert query_graph(g, "chains", source="app", element="other")["paths"] == []
    assert query_graph(g, "chains", source="tool", element="bootstrap", scope="run")["paths"] == []
    assert query_graph(g, "chains", source="tool", element="bootstrap", scope="build")["paths"][0]["nodes"] == [
        "tool",
        "bootstrap",
    ]


def test_chains_cli_plain_output_and_truncation(tmp_path, capsys):
    path = tmp_path / "graph.json"
    write_snapshot(graph(), path)
    args = ["app", "lib", "--snapshot", str(path)]
    assert main_chains(args) == 0
    assert capsys.readouterr().out == "app -> mid -> lib\napp -> tool -> lib\n"
    assert main_chains(args + ["--max-chains", "1"]) == 3
    output = capsys.readouterr()
    assert output.out == "app -> mid -> lib\n" and "limit reached" in output.err
    assert main_chains(args + ["--max-chains", "1", "--format", "json"]) == 3
    assert json.loads(capsys.readouterr().out)["truncated"] is True
    assert main_chains(["lib", "app", "--snapshot", str(path)]) == 1
    assert capsys.readouterr().out == ""
    with pytest.raises(SystemExit):
        main_chains(args + ["--max-chains", "0"])


def test_chains_long_path_without_recursion():
    from bst_tools.tree.headless import dependency_chains

    names = [str(i) for i in range(1500)]
    g = Graph([names[0]], dict.fromkeys(names, {}), {(a, b): frozenset(["run"]) for a, b in zip(names, names[1:])}, {})
    assert dependency_chains(g, names[0], names[-1], 1) == ([names], False)


def test_multi_root_build_keeps_root_and_runtime_occurrences_separate():
    from bst_tools.tree.semantic import SemanticDiff
    from bst_tools.tree.size import size_report

    g = graph()
    g.targets = ["app", "tool"]
    view = g.scoped("build")
    assert view.paths_to("bootstrap") == [["tool", "bootstrap"]]
    assert view.paths_to("lib") == [["app", "tool", "lib"]]
    model = SemanticDiff(g, g)
    for name in ("bootstrap", "lib"):
        paths = query_graph(g, "paths", scope="build", element=name)["paths"]
        assert [p["nodes"] for p in paths] == [
            path for root in g.targets if (path := model.path(0, root, name, "build"))
        ]
    reverse = query_graph(g, "rdeps", scope="build", element="bootstrap")
    assert reverse["consumers"] == ["tool"]
    assert query_graph(g, "rdeps", scope="build", element="lib")["consumers"] == ["app", "tool"]
    assert query_graph(g, "tree", scope="build", match="bootstrap")["roots"] == ["tool"]
    assert query_graph(g, "tree", scope="build", match="lib")["roots"] == ["app"]
    lines = render_graph(query_graph(g, "tree", scope="build")).splitlines()
    assert "    bootstrap [build]" not in lines
    assert "  bootstrap [build]" in lines and "    lib [run]" in lines
    sizes = {r["element"]: r for r in size_report(view, {})["roots"]}
    assert sizes["app"]["closure"]["missing"] == ["app", "lib", "tool"]
    assert sizes["tool"]["closure"]["missing"] == ["bootstrap", "tool"]
    assert sizes["tool"]["exclusive"]["missing"] == ["bootstrap"]

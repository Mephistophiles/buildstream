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
import io
import json
import sys

import pytest
from .test_core import graph
from textual.widgets import Input, Static, Tree

from bst_tools.tree.browse import main as browse
from bst_tools.tree.headless import main_print
from bst_tools.tree.model import write_snapshot
from bst_tools.tree.tui import Explorer


@pytest.mark.parametrize("scope", ["all", "build", "run"])
@pytest.mark.parametrize("output", ["text", "json"])
def test_print_matches_file_and_stdin(scope, output, capsys, tmp_path, monkeypatch):
    path = tmp_path / "graph.json"
    write_snapshot(graph(), path)
    options = ["--scope", scope, "--match", "LIB", "--format", output]
    assert main_print(["--snapshot", str(path), *options]) == 0
    expected = capsys.readouterr().out
    assert "sub:lib.bst" in expected
    monkeypatch.setattr(sys, "stdin", io.StringIO(path.read_text()))
    assert main_print(["--snapshot", "-", *options]) == 0
    assert capsys.readouterr().out == expected
    if output == "json":
        assert json.loads(expected)["query"] == "tree"


def test_invalid_invocations_and_terminal_guard(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    assert browse(["app.bst"]) == 2
    assert "bst-print" in capsys.readouterr().err
    for args in ([], ["--snapshot", "f", "-C", "."], ["app.bst", "--snapshot", "f"]):
        assert browse(args) == 2
        assert main_print(args) == 2
    assert browse(["--snapshot", "-"]) == 2
    assert not capsys.readouterr().out


def test_live_commands_share_options_and_inspection(monkeypatch, capsys, stub_bst):
    for stream in (sys.stdin, sys.stdout):
        monkeypatch.setattr(stream, "isatty", lambda: True)

    def capture(targets, directory, options, *, run, runtime=None):
        if runtime is not None:
            assert runtime.executable == stub_bst
            monkeypatch.setenv("BST_TOOLS_BST", "/missing/after-capture")
        assert targets == ["app.bst", "compiler.bst"] and directory == "/project"
        assert options == [["arch", "aarch64"], ["debug", "True"]]
        assert (run.timeout, run.limit) == (300, 1234567)
        return graph()

    def launch(app):
        assert app.scope == "build" and app.loader().targets == ["app.bst"]
        inspector = app.inspector_factory()
        assert inspector.base[0] == stub_bst
        assert "aarch64" in inspector.base and "/project" in inspector.base
        assert inspector.run.timeout == 300 and inspector.run.limit == 1234567
        inspector.cancel()
        return 0

    monkeypatch.setattr("bst_tools.tree.browse.capture", capture)
    monkeypatch.setattr("bst_tools.tree.headless.capture", capture)
    monkeypatch.setattr(Explorer, "run", launch)
    args = [
        "app.bst",
        "-C",
        "/project",
        "-o",
        "arch",
        "aarch64",
        "compiler.bst",
        "--option",
        "debug",
        "True",
        "--scope",
        "build",
        "--timeout",
        "300",
        "--output-limit",
        "1234567",
    ]
    assert browse(args) == 0
    assert main_print(args) == 0
    assert "compiler.bst [build]" in capsys.readouterr().out


async def test_offline_browser_paths_cache_scope_and_reverse(tmp_path, monkeypatch):
    path = tmp_path / "graph.json"
    write_snapshot(graph(), path)
    with monkeypatch.context() as patch:
        for stream in (sys.stdin, sys.stdout):
            patch.setattr(stream, "isatty", lambda: True)
        apps = []
        patch.setattr(Explorer, "run", lambda app: apps.append(app))
        assert browse(["--snapshot", str(path), "--scope", "build"]) == 0
    (app,) = apps
    assert app.inspector_factory is None
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.press("/")
        app.query_one(Input).value = ".bst"
        await pilot.press("enter", "n", "n")
        await pilot.pause()
        assert app.query_one(Tree).cursor_node.data == ("app.bst", "compiler.bst", "sub:lib.bst")
        parents = app.search_parents
        await pilot.press("w")
        assert "compiler.bst" in str(app.query_one("#details", Static).content)
        await pilot.press("r", "escape")
        await pilot.pause()
        assert app.selected() == "sub:lib.bst" and app.search_parents is parents
        await pilot.press("S")
        assert app.scope == "all" and app.search_parents is None
        await pilot.press("/")
        app.query_one(Input).value = "sub:lib"
        await pilot.press("enter")
        await pilot.pause()
        assert app.query_one(Tree).cursor_node.data == ("app.bst", "sub:lib.bst")

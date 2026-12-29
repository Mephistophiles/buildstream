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
from pathlib import Path
import sys
import tarfile

import pytest
from .test_diff_tui import pair
from .test_input_diff import pair as provenance_pair
from .test_semantic_tui import pair as routes_pair
from textual.widgets import DataTable, RichLog, Select

from bst_tools.tree.model import write_snapshot
from bst_tools.tree.review import main, read_report
from bst_tools.tree.review_files import ArtifactScreen
from bst_tools.tree.review_tui import ReviewApp, ReviewRoutes


def detail(app):
    return "\n".join(line.text for line in app.screen.query_one(RichLog).lines)


def report():
    return {
        "format_version": 1,
        "comparison": "artifacts",
        "changes": [
            {
                "change": "modified",
                "path": "etc/test[1]",
                "old": {"size": 1},
                "new": {"size": 3},
                "fields": ["content"],
            },
            {"change": "added", "path": "bin/helper", "old": None, "new": {"mode": 493}},
        ],
        "text_diffs": {"etc/test[1]": "-x\n+xyz"},
        "analyses": [{"tool": "abidiff", "path": "bin/helper", "status": "changed"}],
    }


def test_review_cli_no_tty_and_invalid_bindings(tmp_path, capsys, monkeypatch):
    files = []
    for g, name in zip(pair(), ("before", "after")):
        path = tmp_path / name
        write_snapshot(g, path)
        files.append(str(path))
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    assert main(files) == 2
    assert "TTY" in capsys.readouterr().err
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    path = tmp_path / "diff.json"
    path.write_text(json.dumps(report()))
    pair_args = ["--artifact-report", "app.bst", str(path)]
    launched = []
    monkeypatch.setattr(ReviewApp, "run", lambda app: launched.append(app))
    for args in (
        ["--target", "bogus"],
        ["--artifact-report", "bogus", str(path)],
        pair_args * 2,
        ["--artifact-report", "app.bst", files[0]],
    ):
        assert main(files + args) == 2
    assert not launched
    assert (
        main(files + pair_args + ["--target", "tool[1].bst", "--scope", "build", "--history", "--group-by", "cause"])
        == 0
    )
    (app,) = launched
    assert app.target == "tool[1].bst" and app.scope == "build" and app.grouped and app.show_history
    assert app.artifacts["app.bst"] == report()
    bad = report()
    bad["changes"] *= 2
    path.write_text(json.dumps(bad))
    with pytest.raises(ValueError):
        read_report(path)


@pytest.mark.parametrize("size", [(80, 24), (140, 36)])
async def test_review_shared_selection_input_keys_and_saved_artifacts(size):
    name = "tool[1].bst"
    app = ReviewApp(*pair(), artifacts={name: report()}, grouped=True)
    async with app.run_test(size=size) as pilot:
        await pilot.pause()
        assert app.row_names == ["app.bst", name] and app.query_one(RichLog).size.height >= 4
        await pilot.press("down", "d")
        assert name in detail(app) and "[build]" in detail(app)
        await pilot.press("K")
        assert "a" * 64 in detail(app) and "b" * 64 in detail(app)
        await pilot.press("i")
        assert "CFLAGS" in detail(app) and "-O3" in detail(app)
        await pilot.press("a")
        await pilot.pause()
        assert isinstance(app.screen, ArtifactScreen)
        assert "etc/test[1]" in detail(app) and "+xyz" in detail(app)
        await pilot.press("/", "h", "e", "l", "p")
        await pilot.pause()
        assert "abidiff" in detail(app) and "bin/helper" in detail(app)
        await pilot.press("escape", "escape")
        await pilot.pause()
        assert app.selected_name == name and app.query_one("#section", Select).value == "inputs"
        app.query_one("#review-scope", Select).value = "run"
        await pilot.pause()
        assert app.row_names == ["app.bst"]
        await pilot.press("a")
        assert "No artifact pair" in detail(app)


async def test_review_follow_route_between_targets_and_restore_context():
    app = ReviewApp(*routes_pair())
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.press("m")
        await pilot.pause()
        assert isinstance(app.screen, ReviewRoutes)
        app.screen.query_one("#sem-target", Select).value = "other"
        app.screen.query_one("#sem-scope", Select).value = "build"
        await pilot.pause()
        assert app.screen.selected_name == "tool"
        await pilot.press("enter")
        await pilot.pause()
        assert (app.target, app.scope, app.selected_name) == ("other", "build", "tool")
        await pilot.press("d")
        assert "other" in detail(app) and "outside scope" in detail(app)
        await pilot.press("m", "escape")
        await pilot.pause()
        assert app.selected_name == "tool"
        assert app.query_one(DataTable).has_focus


async def test_review_history_and_single_sided_target():
    old, new = provenance_pair()
    new.nodes["new.bst"] = dict(new.nodes["app.bst"])
    new.targets.append("new.bst")
    new.details["new.bst"] = new.details["app.bst"]
    new.provenance["new.bst"] = dict(new.provenance["app.bst"], element="new.bst")
    app = ReviewApp(old, new)
    async with app.run_test() as pilot:
        await pilot.press("i")
        assert "project.conf:12:3" in detail(app)
        await pilot.press("h")
        assert "effective (define)" in detail(app)
        app.query_one("#review-target", Select).value = "new.bst"
        await pilot.pause()
        await pilot.press("d")
        assert "Before   absent" in detail(app)
        await pilot.press("m")
        assert len(app.screen_stack) == 1


async def test_review_archive_diff_and_cleanup(tmp_path):
    files = []
    for name in ("before", "after"):
        path = tmp_path / (name + ".tar")
        with tarfile.open(path, "w") as tar:
            info = tarfile.TarInfo("etc/config")
            data = (name + "\n").encode()
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        files.append(str(path))
    app = ReviewApp(*pair(), artifacts={"app.bst": tuple(files)})
    async with app.run_test() as pilot:
        await pilot.press("a")
        await app.workers.wait_for_complete()
        await pilot.pause()
        screen = app.screen
        assert "content" in detail(app)
        await pilot.press("enter")
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert "-before" in detail(app) and "+after" in detail(app)
        await pilot.press("escape", "escape")
        await pilot.pause()
        assert screen.cancelled.is_set()


@pytest.mark.parametrize("size", [(80, 24), (140, 36)])
async def test_plans_follow_unexpected_build_and_return_to_inputs(tmp_path, size):
    from .test_build_history import event
    from .test_build_log import END, START

    from bst_tools.tree.build_log import read_log
    from bst_tools.tree.review_plans import PlanScreen

    old, new = pair()
    name = "tool[1].bst"
    old.cache_state = dict.fromkeys(old.nodes, "buildable")
    new.cache_state = dict.fromkeys(new.nodes, "cached")
    path = tmp_path / "build.log"
    path.write_text(START + event(name, "00:00:04").replace("deadbeef", "bbbbbbbb") + END)
    app = ReviewApp(old, new, scope="run", build_log=read_log(path))
    async with app.run_test(size=size) as pilot:
        await pilot.press("p")
        await pilot.pause()
        assert isinstance(app.screen, PlanScreen)
        assert app.screen.selected() == name
        assert "Unexpected build" in detail(app)
        await pilot.press("i")
        await pilot.pause()
        assert app.selected_name == name and app.scope == "all"
        assert "CFLAGS" in detail(app)
        await pilot.press("p", "/", "t", "o", "o", "l", "escape", "enter")
        await pilot.pause()
        assert app.selected_name == name and "b" * 64 in detail(app)
        await pilot.press("p", "escape")
        assert app.selected_name == name


async def test_plan_navigation_for_unchanged_element_in_another_root():
    old, _ = pair()
    old.targets.append("mystery.bst")
    old.cache_state = dict.fromkeys(old.nodes, "cached")
    new = type(old).from_dict(json.loads(json.dumps(old.as_dict())))
    new.cache_state["mystery.bst"] = "buildable"
    app = ReviewApp(old, new)
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.press("p", "x")
        await pilot.pause()
        assert app.screen.rows == ["mystery.bst"]
        await pilot.press("K")
        await pilot.pause()
        assert app.target == app.selected_name == "mystery.bst"
        assert "a" * 64 in detail(app)


def test_review_plan_cli(tmp_path, monkeypatch):
    from .test_build_log import END, START

    before, after = pair()
    files = [str(tmp_path / name) for name in ("before.json", "after.json")]
    write_snapshot(before, files[0])
    write_snapshot(after, files[1])
    path = tmp_path / "build.log"
    path.write_text(START + END)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    launched = []
    monkeypatch.setattr(ReviewApp, "run", lambda app: launched.append(app))
    assert main(files + ["--actual", str(path)]) == 2
    assert main(files + ["--actual", "-", "--cold"]) == 2
    assert main(files + ["--jobs", "3"]) == 2
    assert not launched
    assert main(files + ["--actual", str(path), "--cold", "--deps", "none", "--target", "app.bst"]) == 0
    (app,) = launched
    assert app.plan_targets == ["app.bst"] and app.planning["deps"] == "none"
    assert app.planning["cold"] and app.build_log["session"] == "success"


def archive_pair(tmp_path):
    files = []
    for side in ("old", "new"):
        archive = tmp_path / (side + ".tar")
        with tarfile.open(archive, "w") as tar:
            info = tarfile.TarInfo("lib/demo.so")
            content = b"\x7fELF" + side.encode()
            info.size = len(content)
            tar.addfile(info, io.BytesIO(content))
        files.append(str(archive))
    return tuple(files)


async def test_review_uses_diff_session_and_never_reruns_saved_analyses(tmp_path, monkeypatch, capsys):
    from bst_tools.diff.cli import main as artifact_diff

    files = archive_pair(tmp_path)
    for tool in ("abidiff", "bloaty", "diffoscope"):
        executable = tmp_path / tool
        executable.write_text("#!/bin/sh\necho ran-" + tool + "\n")
        executable.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    assert artifact_diff([*files, "--archives", "--format", "json"]) == 0
    expected = json.loads(capsys.readouterr().out)
    app = ReviewApp(*pair(), artifacts={"app.bst": files})
    async with app.run_test() as pilot:
        await pilot.press("a")
        await app.workers.wait_for_complete()
        screen = app.screen
        assert screen.report["changes"] == expected["changes"]
        assert screen.report["providers"] == expected["providers"]
        for key, tool in (("a", "abidiff"), ("b", "bloaty"), ("d", "diffoscope"), ("D", "diffoscope")):
            await pilot.press(key)
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert "ran-" + tool in detail(app)
        saved = screen.report
        assert [row["path"] for row in saved["analyses"]] == ["lib/demo.so"] * 3 + [None]
        await pilot.press("escape")
        await pilot.pause()
        assert not screen.session.root.exists()

    path = tmp_path / "report.json"
    path.write_text(json.dumps(saved))
    for file in files:
        Path(file).unlink()
    app = ReviewApp(*pair(), artifacts={"app.bst": read_report(path)})
    async with app.run_test() as pilot:
        await pilot.press("a")
        await pilot.pause()
        screen = app.screen
        assert screen.session is None and "ran-abidiff" in detail(app)
        assert not screen.check_action("analyze", ("diffoscope",))
        await pilot.press("d", "D")
        assert app.screen is screen and screen.report == saved


async def test_review_cancel_analyzer_reaps_process_and_removes_copies(tmp_path, monkeypatch):
    import asyncio

    executable = tmp_path / "diffoscope"
    executable.write_text("#!/bin/sh\nexec /bin/sleep 30\n")
    executable.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    app = ReviewApp(*pair(), artifacts={"app.bst": archive_pair(tmp_path)})
    async with app.run_test() as pilot:
        await pilot.press("a")
        await app.workers.wait_for_complete()
        screen = app.screen
        await pilot.press("d")
        for _ in range(100):
            process = screen.session.runner.process
            if process is not None:
                break
            await asyncio.sleep(0.02)
        assert process and screen.busy
        await pilot.press("escape")
        for _ in range(100):
            if process.poll() is not None and not screen.session.root.exists():
                break
            await asyncio.sleep(0.02)
        assert process.poll() is not None and process.returncode != 0
        assert not screen.session.root.exists() and screen.cancelled.is_set()
        assert app.screen is not screen


def test_check_both_provider_identities(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(ReviewApp, "run", lambda app: 0)
    files = []
    for graph, side in zip(pair(), ("before", "after")):
        path = tmp_path / side
        write_snapshot(graph, path)
        files.append(str(path))
    path = tmp_path / "diff.json"
    args = [*files, "--artifact-report", "app.bst", str(path)]
    data = report()
    data["providers"] = [{"source": "cas", "element": "app.bst", "key": k * 64} for k in ("a", "b")]
    path.write_text(json.dumps(data))
    assert main(args) == 0
    for side in (0, 1):
        for key in ("element", "key"):
            row = data["providers"][side]
            original = row[key]
            row[key] = "mismatch"
            path.write_text(json.dumps(data))
            assert main(args) == 2
            assert "mismatch" in capsys.readouterr().err
            row[key] = original


async def test_release_review_uses_cli_witnesses(tmp_path, monkeypatch, capsys):
    from bst_tools.tree.review_releases import ReleaseApp
    from .test_release_compare import arguments, collection, run

    before = collection(tmp_path / "a")
    after = collection(tmp_path / "b")
    after[1].pop()
    args = arguments(before, after)
    result = run(capsys, args)
    apps = []
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(ReleaseApp, "run", lambda app: apps.append(app))
    assert main(args) == 0
    (app,) = apps
    assert app.report == result
    async with app.run_test(size=(110, 30)) as pilot:
        await pilot.pause()
        assert "verified import sdk:dep" in detail(app)
        assert "missing-evidence" in detail(app)
        await pilot.press("g")
        assert "missing-repository" in detail(app)


async def test_three_repository_missing_copy_in_review(tmp_path, monkeypatch, capsys):
    from core.release_workflow import exercise

    from bst_tools.tree.review_releases import ReleaseApp
    from bst_tools.tree.sbom_cli import main as sbom

    args, result = exercise(tmp_path)
    assert sbom(args) == 2
    text = capsys.readouterr().out
    gap = "unmapped-destination   product:img   after   '/opt/codec.dat'"
    assert gap in text and "missing-evidence" in text
    apps = []
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(ReleaseApp, "run", lambda app: apps.append(app))
    assert main(args) == 0
    (app,) = apps
    assert app.report == result
    async with app.run_test(size=(140, 32)) as pilot:
        await pilot.pause()
        assert "product:img   missing-evidence" in detail(app)
        assert "copy '/share/codec.dat' -> '/opt/codec.dat'" in detail(app)
        await pilot.press("g")
        assert gap in detail(app) and "missing evidence   status 2" in detail(app)


async def test_required_paths_in_review_without_any_matching_route(tmp_path, monkeypatch, capsys):
    from bst_tools.tree.review_releases import ReleaseApp
    from .test_release_compare import assembled_args, assembled_pair, run
    from .test_release_expectations import expected, omit

    side = omit(assembled_pair(tmp_path / "side"))
    pins = str(expected(side))
    args = assembled_args(side, side) + [
        "--before-expectations", pins, "--after-expectations", pins, "--require-complete",
        "--index", str(tmp_path / "review.db"),
    ]
    result = run(capsys, args, 2)
    apps = []
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(ReleaseApp, "run", lambda app: apps.append(app))
    assert main(args) == 0
    (app,) = apps
    assert app.report == result and not result["changes"]
    async with app.run_test(size=(132, 30)) as pilot:
        await pilot.press("g")
        for label in ("before", "after"):
            assert f"unmapped-destination   sdk:img   {label}   '/x'" in detail(app)


async def test_declared_tools_in_release_review(tmp_path, monkeypatch, capsys):
    from bst_tools.tree.review_releases import ReleaseApp
    from .test_release_compare import arguments, collection, run

    before = collection(tmp_path / "a", metadata={"tools": [{"name": "clang", "version": "17.0.6"}]})
    after = collection(tmp_path / "b")
    args = arguments(before, after)
    result = run(capsys, args)
    apps = []
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(ReleaseApp, "run", lambda app: apps.append(app))
    assert main(args) == 0
    (app,) = apps
    assert app.report == result
    async with app.run_test(size=(140, 32)) as pilot:
        await pilot.pause()
        assert str(app.cells(0)[-1]) == "tools"
        assert "producer base:img" in detail(app)
        assert "17.0.6 -> 22.1.3" in detail(app)
        assert "verified import sdk:dep" in detail(app)

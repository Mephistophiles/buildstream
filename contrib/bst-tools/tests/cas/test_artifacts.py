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
"""Cross-provider invariants, local-only consumers and resource lifetimes."""

from concurrent.futures import ThreadPoolExecutor
import io
import json
import shutil
import tarfile
import threading

import pytest

from bst_tools import artifacts
from bst_tools.core.process import Cancelled, Execution
from bst_tools.diff.artifacts import ArtifactComparison


def archive(path, content=b"needle\n", *, duplicate=False):
    with tarfile.open(path, "w") as tar:
        for name in ["data", "./data"] if duplicate else ["./data"]:
            member = tarfile.TarInfo(name)
            member.size = len(content)
            member.mode = 0o755
            tar.addfile(member, io.BytesIO(content))
        link = tarfile.TarInfo("outside")
        link.type = tarfile.SYMTYPE
        link.linkname = "/etc/passwd"
        tar.addfile(link)
    return path


def test_same_file_from_all_providers(tmp_path, cas, database):
    path = archive(tmp_path / "test.tar")
    blob = cas.put(b"needle\n")
    root = cas.tree(files=[("data", blob, True)], links=[("outside", "/etc/passwd")])

    class Project:
        def report(self, names, fields):
            return [{"name": "a", "full-key": "k", "artifact-cas-digest": root}]

        def checkout_command(self, name):
            return ["checkout", name]

    def runner(command, **kwargs):
        assert command == ["checkout", "a"]
        kwargs["stdout_file"].write(path.read_bytes())
        return Execution(0)

    keys = {"a": "k"}
    with artifacts.open_cas(cas.directory, database) as index:
        local = next(artifacts.read_many(keys, project=Project(), index=index)).require()
        saved = next(artifacts.read_many(keys, archives={"a": path})).require()
        assert local.provider == artifacts.Provider("cas", "a", "k", root)
        assert not local.provider.may_fetch and not saved.provider.may_fetch
        assert artifacts.Artifact.from_tree(index, root).provider.element is None
        exports = artifacts.read_many(keys, project=Project(), export=True, runner=runner)
        live = next(exports).require()
        assert live.provider.may_fetch
        assert live.provider.tree == root
        for item in (local, saved, live):
            assert item.digest("data") == blob
            assert list(item.listing()) == list(saved.listing())
            with item.stream("data") as stream:
                assert stream.read() == b"needle\n"
            with item.files() as (directory, _):
                assert [p.name for p in directory.iterdir()] == ["data"]
                data = directory / "data"
                assert not data.samefile(cas.path(blob))
                assert data.read_bytes() == b"needle\n"
            assert not directory.exists()
        exports.close()
        assert not live.archive.path.exists()


def test_eviction_and_cancellation(cas, database):
    stop = threading.Event()
    blob = cas.put(b"test")
    root = cas.tree(files=[("file", blob, False)])
    with artifacts.open_cas(cas.directory, database, cancelled=stop) as index:
        item = artifacts.Artifact.from_tree(index, root)
        with pytest.raises(ValueError, match="changed"):
            with item.stream("file"):
                cas.path(blob).unlink()
        with pytest.raises(ValueError, match="unavailable"):
            item.preview("file")
        with pytest.raises(ValueError, match="unavailable"):
            artifacts.Artifact.from_tree(index, root)
        stop.set()
        with pytest.raises(Cancelled):
            artifacts.Artifact.from_tree(index, root)


def test_partial_results_and_no_implicit_export(tmp_path):
    bad = archive(tmp_path / "bad.tar", duplicate=True)
    good = archive(tmp_path / "good.tar")
    keys = dict.fromkeys(["bad", "good", "missing"])
    results = list(artifacts.read_many(keys, archives={"bad": bad, "good": good}))
    assert "Duplicate" in results[0].error
    assert results[1].require().entries["data"]["size"] == 7
    assert "Missing" in results[2].error
    with pytest.raises(ValueError, match="exactly one"):
        list(artifacts.read_many(keys, project=object()))
    with pytest.raises(ValueError, match="exactly one"):
        list(artifacts.read_many(keys, archives={}, export=True))


def test_checkout_changed_while_exporting(tmp_path):
    path = archive(tmp_path / "test.tar")

    class Project:
        identity = iter(["before", "after"])

        def report(self, names, fields):
            return [{"full-key": "key", "artifact-cas-digest": next(self.identity)}]

        def checkout_command(self, name):
            return ["checkout"]

    def runner(command, **kwargs):
        kwargs["stdout_file"].write(path.read_bytes())
        return Execution(0)

    (result,) = artifacts.read_many({"x": "key"}, project=Project(), export=True, runner=runner)
    assert "identity changed" in result.error and result.artifact is None


def test_diff_trees(cas, database, capsys, monkeypatch):
    from bst_tools.diff.cli import main
    from bst_tools.diff import artifacts as comparison

    monkeypatch.setattr(comparison, "Project", lambda *a, **k: pytest.fail("raw digests must not need a project"))
    roots = []
    for value, executable in [(b"one", False), (b"two", True)]:
        sub = cas.tree(files=[("data", cas.put(value), executable)])
        roots.append(cas.tree(directories=[("dir", sub)]))
    args = ["--cas-trees", "--cas-directory", str(cas.directory), "--cas-index", str(database), *roots]
    assert main([*args, "--format", "json", "--check"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert not report["may_fetch"]
    assert [p["tree"] for p in report["providers"]] == roots
    (change,) = report["changes"]
    assert change["path"] == "dir/data" and change["fields"] == ["executable", "content"]
    assert main([*args, "--diffoscope"]) == 2
    assert "--path" in capsys.readouterr().err
    assert main([*args, "--archives"]) == 2


def test_worker_lifetime_and_current_owner(cas, database, monkeypatch):
    from bst_tools.diff import artifacts as comparison

    class Project:
        def __init__(self, *args, **kwargs):
            pass

        def report(self, names, fields):
            return [{"name": n, "full-key": n, "artifact-cas-digest": roots[n]} for n in names]

    roots = {n: cas.tree(files=[("file", cas.put(n.encode()), False)]) for n in ("one", "two")}
    monkeypatch.setattr(comparison, "Project", Project)
    session = ArtifactComparison("one", "two", cas_options={"directory": cas.directory, "database": database})
    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(session.load).result()
        index = session.cas
        assert index.identity_queries == 2
        assert session.report()["providers"][0]["element"] == "one"
        assert "+two" in session.text_diff("file")
        session.close()
        assert index.objects_fd is None
        assert not session.root.exists()
        with pytest.raises(Cancelled):
            pool.submit(session.text_diff, "file").result()


def test_search_saved_archives_without_bst(tmp_path, monkeypatch, capsys):
    from bst_tools.grep import cli as grep
    from bst_tools.blame import cli as blame

    monkeypatch.setenv("BST_CAS_DIRECTORY", str(tmp_path / "absent"))
    for module in (blame, grep):
        monkeypatch.setattr(module, "Project", lambda *a: pytest.fail("offline archive opened a project"))
    first = archive(tmp_path / "first.tar")
    second = archive(tmp_path / "second.tar", b"second\n")
    args = ["--archive", "first", str(first), "--archive", "second", str(second), "--json"]
    assert blame.main([*args, "--diff", "data"]) == 0
    record, summary = map(json.loads, capsys.readouterr().out.splitlines())
    assert record["content_comparison"] == "different"
    assert record["diffs"] and summary["coverage"]["complete"]
    assert blame.main([*args, "--cas", "data"]) == 2
    capsys.readouterr()
    assert grep.main(["--checkout", "needle", "one.bst"]) == 2
    capsys.readouterr()
    if shutil.which("rg"):
        assert grep.main([*args, "needle"]) == 0
        record, summary = map(json.loads, capsys.readouterr().out.splitlines())
        assert record["element"] == "first" and record["origin"] == "archive"
        assert summary["matched_files"] == 1 and summary["searched"] == 2


async def test_review_explicit_local_trees(cas, database):
    from argparse import Namespace
    from textual.app import App
    from textual.widgets import RichLog
    from bst_tools.tree.review import attachments
    from bst_tools.tree.review_files import ArtifactScreen

    roots = [cas.tree(files=[("data", cas.put(data), False)]) for data in (b"old\n", b"new\n")]
    args = Namespace(
        archives=[],
        artifact_report=[],
        cas_trees=[["app", *roots]],
        cas_directory=str(cas.directory),
        cas_index=str(database),
    )
    binding = attachments(args, {"app"})["app"]
    app = App()
    async with app.run_test() as pilot:
        screen = ArtifactScreen("app", "all", "app", binding)
        await app.push_screen(screen)
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert not screen.report["may_fetch"]
        assert [p["tree"] for p in screen.report["providers"]] == roots
        assert not screen.check_action("analyze", ("diffoscope", True))
        await pilot.press("enter")
        await app.workers.wait_for_complete()
        text = "\n".join(line.text for line in screen.query_one(RichLog).lines)
        assert "-old" in text and "+new" in text
        await pilot.press("escape", "escape")
        await pilot.pause()
        assert screen.session.cas is None
    args.cas_trees *= 2
    with pytest.raises(ValueError, match="duplicate"):
        attachments(args, {"app"})

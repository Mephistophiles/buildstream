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
"""One initial probe and one boundary check per distinct file in a scan."""

from threading import Event
from unittest.mock import patch

import pytest

from bst_tools.cas import presence
from bst_tools.cas.batch import load_artifacts
from bst_tools.cas.cache import MAX_ERRORS, index_cache
from bst_tools.cas.explore import _Inventory, explore
from bst_tools.cas.index import Index
from bst_tools.core.cancellation import Cancelled

from .test_explore import ref


@pytest.mark.parametrize("trees, paths", [(1, 32), (64, 1), (64, 32)])
def test_shared_probes_are_independent_of_path_and_tree_counts(cas, database, trees, paths):
    shared = cas.put(b"libshared")
    files = [(f"lib{i}", shared, bool(i % 2)) for i in range(paths)]
    for number in range(trees):
        key = f"{number:064x}"
        root = cas.tree(files + [("other", cas.put(key.encode()), False)])
        ref(cas, "p/llvm/" + key, "a", root)
    with Index(cas.directory, database) as index:
        for warm in (False, True):
            before = index.stats()
            with patch.object(index, "_open", wraps=index._open) as opened:
                report = explore(index)
            assert report["complete"] and report["unique_bytes"] == 9 + trees * 64
            assert report["rows"][0]["variants"] == trees
            assert sum(call.args == (shared,) for call in opened.call_args_list) == 2
            after = index.stats()
            assert after["hits"] - before["hits"] == (trees if warm else 0)
            assert after["directory_verifications"] - before["directory_verifications"] == trees * (2 if warm else 3)
            assert after["file_probes"] - before["file_probes"] == 2 * (trees + 1)
            assert after["file_reads"] == 0
        entries = [e for e in index.tree(root) if e["digest"] == shared]
        assert {(e["path"], e["executable"]) for e in entries} == {("/" + n, mode) for n, _, mode in files}


@pytest.mark.parametrize("lost", ["file", "directory"])
def test_gc_during_aggregation_removes_affected_aliases_and_recomputes_sharing(cas, scan, tmp_path, monkeypatch, lost):
    shared = cas.put(b"common")
    nested = cas.tree([("a", shared, False)])
    good = cas.tree([("b", cas.put(b"kept"), True)])
    first = cas.tree(directories=[("dir", nested)])
    second = cas.tree(directories=[("other", nested)])
    ref(cas, "p/llvm/weak", "a", first)
    ref(cas, "p/llvm/strong", "a", first)
    ref(cas, "p/llvm/survivor", "b", good)
    ref(cas, "p/tool/build", "c", good, second)
    baseline, output = tmp_path / "before", tmp_path / "after"
    assert scan("--inventory", str(baseline))["shared_bytes"] == 10
    measure = _Inventory.measure
    digest = shared if lost == "file" else nested

    def collect(self, owner, variants):
        result = measure(self, owner, variants)
        cas.path(digest).unlink(missing_ok=True)
        return result

    monkeypatch.setattr(_Inventory, "measure", collect)
    report = scan("--compare", str(baseline), "--inventory", str(output), code=2)
    assert not report["complete"] and report["comparison"] is None and not output.exists()
    assert [e["ref"] for e in report["errors"]] == ["p/llvm/strong", "p/llvm/weak", "p/tool/build"]
    assert all(digest in e["message"] for e in report["errors"])
    assert report["unique_bytes"] == 4 and report["shared_bytes"] == 0
    (row,) = report["rows"]
    assert row["exclusive_bytes"] == 4 and row["strong_keys"] == ["b" * 64]
    assert row["refs"] == row["variants"] == 1


def test_index_cache_reports_every_alias_and_rechecks_seen_trees(cas, database):
    shared = cas.put(b"x")
    root = cas.tree([("one", shared, False)])
    for name in ("weak", "strong"):
        ref(cas, "p/tool/" + name, "a", root)
    seen = set()
    with Index(cas.directory, database) as index:
        assert index_cache(index, seen=seen)["complete"]
        assert seen == {root}
        result = index_cache(index, progress=lambda _: cas.path(shared).unlink(missing_ok=True), seen=seen)
        assert not result["complete"] and not seen
        assert {e["ref"] for e in result["errors"]} == {"p/tool/weak", "p/tool/strong"}
        assert result["stats"]["file_probes"] == 4
        assert not index_cache(index)["complete"]


def test_same_hash_incorrect_size_and_changed_bytes(cas, database):
    shared = cas.put(b"abc")
    bad = shared.split("/")[0] + "/4"
    root = cas.tree([("one", shared, False), ("two", bad, True)])
    ref(cas, "p/tool/bad", "a", root)
    ref(cas, "p/tool/good", "b", cas.tree([("one", shared, True)]))
    with Index(cas.directory, database) as index:
        result = explore(index)
        assert not result["complete"] and result["unique_bytes"] == 3
        assert len(result["errors"]) == 1 and bad in result["errors"][0]["message"]
        assert index.analyze(shared, "test", lambda f: f.read().decode()) == "abc"
        assert index.analyze(shared, "test", lambda _: pytest.fail()) == "abc"
        assert index.stats()["file_reads"] == 1
        cas.path(shared).write_bytes(b"def")
        with pytest.raises(ValueError, match="checksum mismatch"):
            index.analyze(shared, "test", lambda _: pytest.fail())
        assert index.stats()["file_reads"] == 2


def test_batch_checks_all_owners_before_first_yield(cas, database):
    body = cas.put(b"one")
    root = cas.tree([("file", body, False)])
    roots = {"a": root, "b": root, "c": cas.tree([("other", body, True)]), "good": cas.tree()}

    class Project:
        calls = 0

        def report(self, names, fields):
            self.calls += 1
            if self.calls == 2:
                cas.path(body).unlink()
            return [{"name": n, "full-key": n, "artifact-cas-digest": roots[n]} for n in names]

    with Index(cas.directory, database) as index:
        for name, entries, _, error in load_artifacts(index, Project(), roots):
            if name == "good":
                assert entries == [] and error is None
            else:
                assert entries is None and body in error
        assert index.stats()["file_probes"] == 2


def test_cancel_boundary_check_and_retry_on_same_index(cas, database, monkeypatch):
    body = cas.put(b"x")
    ref(cas, "p/tool/a", "a", cas.tree([("one", body, False)]))
    stop = Event()
    with Index(cas.directory, database, cancelled=stop) as index:
        original = index.probe_file

        def cancel(digest):
            if index.file_probes == 1:
                stop.set()
            original(digest)

        with monkeypatch.context() as m:
            m.setattr(index, "probe_file", cancel)
            with pytest.raises(Cancelled):
                explore(index)
        stop.clear()
        cas.path(body).unlink()
        assert not explore(index)["complete"]
        cas.put(b"x")
        assert explore(index)["complete"]


def test_presence_storage_limit_aborts_instead_of_losing_earlier_members(cas, database, monkeypatch):
    files = [(str(i), cas.put(str(i).encode()), False) for i in range(100)]
    ref(cas, "p/tool/a", "a", cas.tree(files))
    with Index(cas.directory, database) as index:
        with monkeypatch.context() as m:
            m.setattr(presence, "MAX_PAGES", 2)
            with pytest.raises(ValueError, match="database.*full"):
                explore(index)
        assert explore(index)["complete"]


def test_changed_size_at_boundary_counts_even_omitted_aliases(cas, database):

    body = cas.put(b"abcd")
    root = cas.tree([("one", body, False)])
    for number in range(MAX_ERRORS + 3):
        ref(cas, f"p/tool/{number}", "a", root)

    def resize(report):
        if report["refs"] == 1:
            cas.path(body).write_bytes(b"abc")

    with Index(cas.directory, database) as index:
        result = index_cache(index, progress=resize)
        assert not result["complete"] and len(result["errors"]) == MAX_ERRORS + 1
        assert all("type or size" in entry["message"] for entry in result["errors"][:-1])
        assert result["errors"][-1]["message"] == "3 additional diagnostics omitted"
        assert index.stats()["file_reads"] == 0


def test_file_and_directory_with_identical_digest_have_distinct_checks(cas, database):
    child = cas.tree([("a", cas.put(b"x"), False)])
    ref(cas, "p/tool/a", "a", cas.tree([("raw", child, False)], directories=[("dir", child)]))
    with Index(cas.directory, database) as index:
        with patch.object(index, "probe_file", wraps=index.probe_file) as probes:
            report = explore(index)
        assert report["complete"]
        assert sum(call.args == (child,) for call in probes.call_args_list) == 2
        assert index.stats()["file_reads"] == 0
        assert index.read_header(child) == cas.path(child).read_bytes()[:4]
        assert index.stats()["file_reads"] == 1

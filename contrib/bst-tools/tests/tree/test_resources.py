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
"""Resource boundaries and work counts independent of machine speed."""

import copy
import gzip
import io
import random
import sys
import zipfile

import pytest
from .test_input_diff import pair
from .test_optimize import history
from .test_semantic import graph

from bst_tools.tree import storage
from bst_tools.tree.explain import analyze
from bst_tools.tree.impact import simulate
from bst_tools.tree.keygraph import KeyGraph
from bst_tools.tree.model import Graph, read_snapshot, write_snapshot
from bst_tools.tree.optimize import optimize
from bst_tools.tree.size import size_report
from bst_tools.tree.snapshot import main as snapshot
from bst_tools.tree.trace import RECORD_LIMIT, records
from bst_tools.tree.traversal import reachable


class Pipe(io.BytesIO):
    def seekable(self):
        return False

    def read(self, size=-1):
        assert 0 <= size <= 1024 * 1024
        return super().read(min(3, size))


@pytest.mark.parametrize("compressed", [True, False])
def test_expanded_bytes_on_fragmented_stdin(tmp_path, monkeypatch, capsys, compressed):
    old, _ = pair()
    path = tmp_path / "source.json"
    write_snapshot(old, path)
    raw = path.read_bytes()
    data = gzip.compress(raw[:10]) + gzip.compress(raw[10:]) if compressed else raw
    monkeypatch.setenv("BST_SNAPSHOT_MAX_BYTES", str(len(raw)))
    monkeypatch.setattr(sys, "stdin", Pipe(data))
    assert read_snapshot("-").as_dict() == old.as_dict()
    monkeypatch.setenv("BST_SNAPSHOT_MAX_BYTES", str(len(raw) - 1))
    monkeypatch.setattr(sys, "stdin", Pipe(data))
    assert snapshot(["--from-snapshot", "-", "--output", str(path)]) == 2
    captured = capsys.readouterr()
    assert not captured.out and "exceeds" in captured.err
    assert path.read_bytes() == raw


def test_text_stdin_counts_utf8_bytes(monkeypatch):
    monkeypatch.setattr(sys, "stdin", io.StringIO('"é"'))
    monkeypatch.setenv("BST_SNAPSHOT_MAX_BYTES", "3")
    with pytest.raises(ValueError, match="exceeds"):
        storage.load_data("-", "full")
    monkeypatch.setenv("BST_SNAPSHOT_MAX_BYTES", "0")
    with pytest.raises(ValueError, match="BST_SNAPSHOT_MAX_BYTES"):
        storage.load_data("-", "full")


def test_packed_selected_sections_and_record_budget(tmp_path, monkeypatch):
    old, _ = pair()
    path = tmp_path / "input.bstsnap"
    write_snapshot(old, path)
    with zipfile.ZipFile(path) as archive:
        sizes = [item.file_size for item in archive.infolist()]
    for i, level in enumerate(("graph", "details", "full"), 1):
        limit = sum(sizes[:i])
        monkeypatch.setenv("BST_SNAPSHOT_MAX_BYTES", str(limit - 1))
        with pytest.raises(ValueError, match="Expanded snapshot"):
            read_snapshot(path, level=level)
        monkeypatch.setenv("BST_SNAPSHOT_MAX_BYTES", str(limit))
        assert read_snapshot(path, level=level).format_version == i
    monkeypatch.setenv("BST_SNAPSHOT_RECORD_BYTES", str(sizes[-1]))
    assert read_snapshot(path).as_dict() == old.as_dict()
    monkeypatch.setenv("BST_SNAPSHOT_RECORD_BYTES", str(sizes[-1] - 1))
    assert read_snapshot(path, level="details").format_version == 2
    with pytest.raises(ValueError, match="provenance record"):
        read_snapshot(path)


def test_packed_spool_counts_prefix_and_closes_on_interrupt(tmp_path, monkeypatch):
    old, _ = pair()
    path = tmp_path / "input.bstsnap"
    write_snapshot(old, path)
    data = path.read_bytes()

    class Interrupted(Pipe):
        def read(self, size=-1):
            if self.tell() > 5:
                raise KeyboardInterrupt
            return super().read(size)

    for stream, limit, error in (
        (Pipe(data), len(data), None),
        (Pipe(data), len(data) - 1, ValueError),
        (Interrupted(data), len(data), KeyboardInterrupt),
    ):
        spool = io.BytesIO()
        monkeypatch.setattr(storage.tempfile, "TemporaryFile", lambda: spool)
        monkeypatch.setattr(sys, "stdin", stream)
        monkeypatch.setenv("BST_SNAPSHOT_SPOOL_BYTES", str(limit))
        if error:
            with pytest.raises(error):
                read_snapshot("-")
        else:
            assert read_snapshot("-").as_dict() == old.as_dict()
        assert spool.closed and not stream.closed


def test_trace_record_and_stream_boundary():
    row = b'{"kind":"x"}'.ljust(RECORD_LIMIT - 1) + b"\n"
    assert list(records(Pipe(row), len(row))) == [{"kind": "x"}]
    for data in (row * 2, b" " + row):
        with pytest.raises(ValueError, match="Trace byte limit"):
            list(records(Pipe(data), len(row) + 1))


def count_calls(monkeypatch, cls, method):
    calls = []
    original = getattr(cls, method)

    def counted(*args, **kwargs):
        calls.append(None)
        return original(*args, **kwargs)

    monkeypatch.setattr(cls, method, counted)
    return calls


def test_review_indexes_are_shared_with_explanation(monkeypatch):
    pytest.importorskip("textual")
    from bst_tools.tree.review_cache import comparison
    from bst_tools.tree.review_tui import ReviewApp

    old = graph({("app", "lib"): ["build"], ("lib", "base"): ["run"]})
    new = copy.deepcopy(old)
    for node in new.nodes.values():
        node["key"] = "b" * 64

    class Series:
        def load(self, before, after):
            return new, old, None, ("new", "old")

    forward = analyze(old, new, limit=100)
    reverse = analyze(new, old, limit=100)
    calls = count_calls(monkeypatch, KeyGraph, "__init__")
    app = ReviewApp(old, new)
    assert app.report == forward
    assert len(calls) == 2
    calls.clear()
    change = comparison(Series(), 1, 2, None, None, "keys", False)
    app.set_comparison(new, old, change.model, change.labels, change.report)
    assert app.report == reverse
    assert len(calls) == 2


def test_suggestions_bound_adjacency_builds(monkeypatch):
    g = graph({("app", str(i)): ["build"] for i in range(1000)})
    calls = count_calls(monkeypatch, Graph, "adjacency")
    assert len(optimize(g, suggest_build="app", limit=None)["suggestions"]["edits"]) == 1000
    assert len(calls) <= 3


def test_single_build_edits_match_full_replay():
    rng = random.Random(217)
    names = list("abcdefghij")
    for i in range(60):
        edges = {
            (p, c): rng.choice([["build"], ["run"], ["build", "run"]])
            for p in names
            for c in names
            if p < c and rng.random() < 0.3
        }
        edges.update({("a", "b"): ["run"], ("b", "c"): ["build"], ("b", "d"): ["build", "run"]})
        g = graph(edges, targets=["a", "c"] if i % 2 else ["a"], extra=names)
        g.cache_state = dict.fromkeys(names, "cached")
        original = copy.deepcopy(g)
        options = {"limit": None, "explain": rng.choice("abcd") if i % 3 else None}
        if i % 4:
            options.update(history=history({n: rng.randint(1, 20) for n in names if rng.random() < 0.9}), jobs=2)
        report = optimize(g, suggest_build="b", **options)
        before = reachable(g.adjacency(), "b", "build")
        batch = []
        for edit in report["suggestions"]["edits"]:
            role = ("b", edit["to"], "build")
            batch.append(role)
            replay = optimize(g, remove_roles=[role], **options)["scenario"]
            after = simulate(g, remove_roles=[role])
            assert edit["lost_build_inputs"] == sorted(before - reachable(after.adjacency(), "b", "build"))
            assert edit["savings"] == {key: replay[key] for key in edit["savings"]}
        assert report["scenario"] == optimize(g, remove_roles=batch, **options)["scenario"]
        assert g == original


def test_chain_sizes_match_independent_closures():
    class Manifest(dict):
        scans = 0

        def values(self):
            Manifest.scans += 1
            return super().values()

    names = [str(i) for i in range(100)]
    g = graph({(p, c): ["run"] for p, c in zip(names, names[1:])}, targets=["0"])
    g.nodes["77"]["kind"] = "stack"
    manifests = {
        n: Manifest(file={"type": "file", "size": 7, "sha256": str(int(n) % 8)}) for n in names if n not in ("77", "48")
    }
    rows = size_report(g, manifests)["elements"]
    assert Manifest.scans <= 5 * len(names)
    # Adding a nested root changes exclusivity without changing any element's closure.
    Manifest.scans = 0
    g.targets.append("49")
    assert rows == size_report(g, manifests)["elements"]
    assert Manifest.scans <= 5 * len(names)

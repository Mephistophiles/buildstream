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
"""One cache can contain aliases, many builds with one output and shared content."""

import json
import os

import pytest
from jsonschema import Draft202012Validator

from bst_tools.cas.cli import main
from bst_tools.cas.reapi import Artifact
from bst_tree import api


def ref(cas, path, key, files=None, build=None):
    item = Artifact(version=2, strong_key=key * 64)
    for digest, field in ((files, item.files), (build, item.buildtree)):
        if digest:
            field.hash, size = digest.split("/")
            field.size_bytes = int(size)
    out = cas.directory.parent / "artifacts/refs" / path
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(item.SerializeToString())
    return out


@pytest.fixture
def scan(cas, database, capsys):
    def run(*options, code=0):
        status = main(
            ["explore", *options, "--cas-directory", str(cas.directory), "--cas-index", str(database), "--json"]
        )
        captured = capsys.readouterr()
        assert status == code, captured
        report = json.loads(captured.out)
        Draft202012Validator(api.report_schema("bst-cas", mode="explore")).validate(report)
        return report

    return run


def test_repeated_builds_and_blob_sharing(cas, scan):
    shared = cas.put(b"12345")
    first = cas.tree(files=[("x", shared, False), ("duplicate", shared, True), ("a", cas.put(b"abc"), False)])
    second = cas.tree(files=[("x", shared, False), ("b", cas.put(b"abcd"), False)])
    build = cas.tree(files=[("o", cas.put(b"1234567"), False), ("x", shared, False)])
    for name in ("weak", "strong"):
        ref(cas, "p/llvm/" + name, "a", first, build)
    ref(cas, "p/llvm/new", "b", second, build)
    ref(cas, "p/llvm/same-output", "c", second, build)
    ref(cas, "p/no-files/missing", "a")
    ref(cas, "q/llvm/a", "a", cas.tree(files=[("x", shared, False), ("big", cas.put(b"x" * 50), False)]))
    report = scan()
    assert report["complete"] and report["refs"] == 6 and report["without_tree"] == 1
    assert report["packages"] == report["matched"] == 2
    assert report["unique_bytes"] == 69 and report["shared_bytes"] == 5
    llvm, other = report["rows"]
    assert llvm == dict(
        element="p/llvm",
        refs=4,
        keys=3,
        strong_keys=[c * 64 for c in "abc"],
        unkeyed_refs=0,
        variants=2,
        bytes=19,
        largest_bytes=16,
        exclusive_bytes=14,
        extra_bytes=3,
    )
    assert other["element"] == "q/llvm" and other["exclusive_bytes"] == 50 and other["extra_bytes"] == 0
    assert scan("--sort", "bytes", "--top", "1")["rows"] == [other]
    assert scan("--sort", "keys", "--all", "p/*")["rows"] == [llvm]
    assert scan("--scope", "files")["rows"][0]["bytes"] == 12
    build_only = scan("--scope", "buildtree")
    assert build_only["unique_bytes"] == 12 and build_only["rows"][0]["variants"] == 1
    assert build_only["rows"][0]["extra_bytes"] == 0
    assert scan() == report


def test_partial_results_after_gc(cas, scan, database, capsys):
    blob = cas.put(b"gone")
    tree = cas.tree(files=[("x", blob, False)])
    ref(cas, "p/lost/a", "a", tree)
    ref(cas, "p/good/b", "", cas.tree(links=[("l", "/outside")]))
    assert scan()["unique_bytes"] == 4
    cas.path(blob).unlink()
    result = scan(code=2)
    assert not result["complete"] and result["errors"][0]["ref"] == "p/lost/a"
    assert result["rows"][0]["unkeyed_refs"] == 1 and result["unique_bytes"] == 0
    assert main(["--cas-directory", str(cas.directory), "--cas-index", str(database), "explore"]) == 2
    output = capsys.readouterr().out
    assert "INCOMPLETE" in output and "p/good" in output and "evictions" in output


def test_invalid_metadata_and_empty_cache(cas, scan):
    refs = cas.directory.parent / "artifacts/refs"
    refs.mkdir(parents=True)
    assert scan()["rows"] == []
    ref(cas, "broken", "a")
    ref(cas, "project/package/key", "z", cas.tree())
    assert len(scan(code=2)["errors"]) == 2


def test_compare_key_turnover_and_disappearing_packages(cas, tmp_path, scan):
    small = cas.tree(files=[("x", cas.put(b"123"), False)])
    gone = ref(cas, "p/gone/a", "a", small)
    ref(cas, "p/app/a", "a", small)
    ref(cas, "p/same/weak", "b", small)
    before = tmp_path / "before.json"
    before.write_text(json.dumps(scan("--all")))
    gone.unlink()
    ref(cas, "p/same/weak", "c", small)
    large = cas.put(b"larger")
    ref(cas, "p/app/b", "b", cas.tree(files=[("x", large, False)]))
    ref(cas, "p/new/a", "a", small)
    change = scan("--compare", str(before))["comparison"]
    assert change["count"] == 4
    assert change["unique_bytes_delta"] == 6
    assert change["changes"] == [
        dict(element="p/app", state="retained", bytes_delta=6, added_keys=1, lost_keys=0),
        dict(element="p/gone", state="disappeared", bytes_delta=-3, added_keys=0, lost_keys=1),
        dict(element="p/new", state="appeared", bytes_delta=3, added_keys=1, lost_keys=0),
        dict(element="p/same", state="retained", bytes_delta=0, added_keys=1, lost_keys=1),
    ]
    cas.path(large).unlink()
    assert scan("--compare", str(before), code=2)["comparison"] is None


@pytest.mark.parametrize(
    "bad", [{"scope": "files"}, {"packages": 2}, {"complete": False}, {"cas_directory": "/elsewhere"}, {"rows": [{}]}]
)
def test_comparison_requires_matching_complete_scan(cas, tmp_path, scan, bad):
    ref(cas, "p/e/a", "a", cas.tree())
    before = tmp_path / "before.json"
    before.write_text(json.dumps(dict(scan(), **bad)))
    assert "--all --json" in scan("--compare", str(before), code=2)["error"]


def test_lost_ref_need_not_release_content(cas, tmp_path, scan):
    tree = cas.tree(files=[("x", cas.put(b"shared"), False)])
    ref(cas, "p/kept/a", "a", tree)
    gone = ref(cas, "p/gone/a", "a", tree)
    saved = tmp_path / "before.json"
    saved.write_text(json.dumps(scan()))
    gone.unlink()
    delta = scan("--compare", str(saved))["comparison"]
    assert delta["unique_bytes_delta"] == 0
    assert delta["changes"][0]["bytes_delta"] == -6


@pytest.mark.parametrize("warm", [False, True])
@pytest.mark.parametrize("payload", [b"BBBB", b"CCC"])
def test_replacement_during_tree_read(cas, scan, tmp_path, monkeypatch, payload, warm):
    from bst_tools.cas.index import Index

    first = cas.tree(files=[("x", cas.put(b"AAA"), False)])
    next_tree = cas.tree(files=[("x", cas.put(payload), False)])
    current = ref(cas, "p/llvm/key", "a", first)
    replacement = ref(cas, "p/llvm/new", "a", next_tree)
    staged = tmp_path / "staged"
    replacement.replace(staged)
    assert staged.stat().st_size == current.stat().st_size
    if warm:
        assert scan()["complete"]
    original = Index.tree

    def replace(index, digest):
        entries = original(index, digest)
        staged.replace(current)
        return entries

    with monkeypatch.context() as patch:
        patch.setattr(Index, "tree", replace)
        during = scan(code=2)
    assert not during["complete"] and during["unique_bytes"] == 3
    assert any(e["ref"] == "p/llvm/key" and "changed" in e["message"] for e in during["errors"])
    quiet = scan()
    assert quiet["complete"] and quiet["unique_bytes"] == len(payload)


@pytest.mark.parametrize("change", ["add", "unlink", "directory", "root", "symlink", "rewrite"])
def test_change_during_aggregation_suppresses_deltas(cas, scan, tmp_path, monkeypatch, change):
    from bst_tools.cas.explore import _Inventory

    tree = cas.tree(files=[("x", cas.put(b"123"), False)])
    current = ref(cas, "p/llvm/key", "a", tree)
    ref(cas, "p/keep/key", "b", tree)
    if change == "rewrite":
        os.utime(current, (1, 1))  # Ensure distinct stamps even on coarse filesystems.
    refs = current.parents[2]
    saved = tmp_path / "before.json"
    before = scan("--all")
    saved.write_text(json.dumps(before))
    measure = _Inventory.measure

    def mutate(inventory, owner, variants):
        result = measure(inventory, owner, variants)
        if owner:
            return result
        if change == "add":
            ref(cas, "p/llvm/new", "c", tree)
        elif change == "unlink":
            current.unlink()
        elif change == "directory":
            current.parent.rename(tmp_path / "removed")
        elif change == "rewrite":
            ref(cas, "p/llvm/key", "d", tree)
        else:
            old = refs.rename(tmp_path / "old")
            if change == "root":
                refs.mkdir()
                (old / "p").rename(refs / "p")
            else:
                refs.symlink_to(old, target_is_directory=True)
        return result

    with monkeypatch.context() as patch:
        patch.setattr(_Inventory, "measure", mutate)
        during = scan("--compare", str(saved), "p/keep", code=2)
    assert during["rows"] == [before["rows"][0]]
    assert not during["complete"] and during["errors"] and during["comparison"] is None
    if change == "add":
        assert any(e["ref"] == "p/llvm/new" and "added" in e["message"] for e in during["errors"])
    if change in ("directory", "unlink"):
        assert any(e["ref"] == "p/llvm/key" and "disappeared" in e["message"] for e in during["errors"])
    saved.write_text(json.dumps(during))
    assert "--all --json" in scan("--compare", str(saved), code=2)["error"]


@pytest.mark.parametrize("warm", [False, True])
@pytest.mark.parametrize("object_kind", ["file", "tree"])
def test_gc_at_tree_lookup_keeps_other_packages(cas, scan, monkeypatch, warm, object_kind):
    from bst_tools.cas.index import Index

    blob = cas.put(b"gone")
    tree = cas.tree(files=[("x", blob, False)])
    ref(cas, "p/lost/a", "a", tree)
    ref(cas, "p/good/b", "b", cas.tree(files=[("y", cas.put(b"ok"), False)]))
    if warm:
        assert scan()["unique_bytes"] == 6
    original = Index.tree

    def collect(index, digest):
        if digest == tree:
            cas.path(blob if object_kind == "file" else tree).unlink()
        return original(index, digest)

    monkeypatch.setattr(Index, "tree", collect)
    result = scan(code=2)
    assert not result["complete"] and result["errors"][0]["ref"] == "p/lost/a"
    assert result["unique_bytes"] == 2 and result["rows"][0]["element"] == "p/good"

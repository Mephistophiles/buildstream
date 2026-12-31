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
"""Private observations preserve key-to-tree associations lost in package totals."""

import json
import stat

import pytest

from bst_tools.cas import bindings
from bst_tools.cas.cli import main
from bst_tools.cas.explore import explore
from bst_tools.cas.index import Index
from bst_tools.core.cancellation import Cancelled

from .test_explore import ref


def trees(cas):
    return [cas.tree(files=[("bin", cas.put(data), False)]) for data in (b"AAA", b"BBB")]


def test_equal_size_turnover_and_filtered_inventory(cas, tmp_path, scan, database, capsys):
    a, b = trees(cas)
    ref(cas, "p/lib/one", "c", a)
    ref(cas, "p/tool/one", "d", b)
    ref(cas, "p/llvm/one", "a", a)
    saved = tmp_path / "before.jsonl"
    before = scan("--inventory", str(saved), "p/llvm")
    assert before == scan("p/llvm") and before["unique_bytes"] == 6
    assert stat.S_IMODE(saved.stat().st_mode) == 0o600
    ref(cas, "p/llvm/one", "a", b)
    args = ["--compare", str(saved)]
    result = scan(*args)["comparison"]
    assert result["count"] == 3 and result["unique_bytes_delta"] == 0
    assert result["bindings_available"] and result["sharing_available"]
    lib, llvm, tool = result["changes"]
    assert lib["exclusive_bytes_delta"] == 3 and tool["exclusive_bytes_delta"] == -3
    assert llvm["changed_keys"] == llvm["files_changed_keys"] == llvm["rebound_refs"] == 1
    assert llvm["changed_key_examples"] == ["a" * 64]
    assert llvm["added_keys"] == llvm["lost_keys"] == llvm["bytes_delta"] == 0
    assert scan(*args, "p/lib")["comparison"]["changes"] == [lib]
    assert scan(*args, "--top", "1")["comparison"]["count"] == 3
    assert main(["explore", "--cas-directory", str(cas.directory), "--cas-index", str(database), *args]) == 0
    text = capsys.readouterr().out
    assert "Retained keys with changed trees   1" in text and "Exclusive bytes" in text


def test_swap_multiple_bindings_alias_and_missing_tree(cas, tmp_path, scan):
    a, b = trees(cas)
    ref(cas, "p/swap/one", "a", a)
    ref(cas, "p/swap/two", "b", b)
    ref(cas, "p/multi/one", "a", a, a)
    ref(cas, "p/multi/two", "a", b, b)
    ref(cas, "p/no-key/anon", "", a)
    ref(cas, "p/empty/absent", "a")
    ref(cas, "p/alias/strong", "a", a)
    weak = ref(cas, "p/alias/weak", "a", a)
    saved = tmp_path / "before"
    scan("--inventory", str(saved))
    records = [json.loads(line) for line in saved.read_text().splitlines()]
    assert records[0]["format_version"] == 1
    assert records[-1]["refs"] == 8 and records[-1]["packages"] == 5
    assert next(row for row in records if row.get("alias") == "anon")["strong_key"] is None
    assert next(row for row in records if row.get("alias") == "absent")["files"] is None
    assert {row["files"] for row in records if row.get("alias") in ("weak", "strong")} == {a}
    assert scan("--compare", str(saved))["comparison"]["count"] == 0
    ref(cas, "p/swap/one", "a", b)
    ref(cas, "p/swap/two", "b", a)
    ref(cas, "p/multi/one", "a", a, b)
    ref(cas, "p/multi/two", "a", b, a)
    ref(cas, "p/no-key/anon", "", b)
    ref(cas, "p/empty/absent", "a", a)
    weak.unlink()
    rows = {r["element"]: r for r in scan("--compare", str(saved))["comparison"]["changes"]}
    assert rows["p/swap"]["changed_keys"] == 2 and rows["p/swap"]["bytes_delta"] == 0
    assert rows["p/multi"]["pairing_only_keys"] == rows["p/multi"]["changed_keys"] == 1
    assert rows["p/no-key"]["rebound_refs"] == 1 and not rows["p/no-key"]["changed_keys"]
    assert rows["p/empty"]["files_changed_keys"] == 1 and not rows["p/empty"]["added_keys"]
    assert rows["p/alias"]["lost_refs"] == 1 and not rows["p/alias"]["lost_keys"]


@pytest.mark.parametrize("scope", ["all", "files", "buildtree"])
def test_scopes_and_new_key_same_output(cas, tmp_path, scan, scope):
    a, b = trees(cas)
    ref(cas, "p/lib/a", "a", a, a)
    ref(cas, "p/tool/a", "a", a, b)
    saved = tmp_path / "before"
    args = ["--scope", scope]
    scan(*args, "--inventory", str(saved))
    ref(cas, "p/lib/a", "a", a, b)
    ref(cas, "p/tool/b", "b", a, a)
    rows = {r["element"]: r for r in scan(*args, "--compare", str(saved))["comparison"]["changes"]}
    assert rows["p/tool"]["added_keys"] == 1
    if scope == "files":
        assert "p/lib" not in rows
        assert rows["p/tool"]["buildtree_changed_keys"] is None
    else:
        assert rows["p/lib"]["buildtree_changed_keys"] == 1
        assert rows["p/lib"]["buildtree_only_keys"] == (1 if scope == "all" else None)
    assert rows["p/tool"]["same_output_keys"] == (None if scope == "buildtree" else 1)


def test_legacy_baseline_explains_missing_detail(cas, tmp_path, scan):
    a, b = trees(cas)
    ref(cas, "p/one/a", "a", a)
    ref(cas, "p/two/b", "b", b)
    saved = tmp_path / "before"
    old = scan()
    saved.write_text(json.dumps(old))
    ref(cas, "p/two/b", "b", a)
    result = scan("--compare", str(saved))["comparison"]
    assert not result["bindings_available"] and result["sharing_available"]
    assert [r["exclusive_bytes_delta"] for r in result["changes"]] == [-3, -3]
    for row in old["rows"]:
        del row["exclusive_bytes"]
    saved.write_text(json.dumps(old))
    limited = scan("--compare", str(saved))["comparison"]
    assert not limited["sharing_available"] and limited["unique_bytes_delta"] == -3


@pytest.mark.parametrize(
    "bad", ["duplicate", "version", "scope", "incomplete", "size", "extra", "truncated", "counts"]
)
def test_invalid_inventory_rejected_before_publication(cas, tmp_path, scan, bad):
    ref(cas, "p/lib/a", "a", cas.tree())
    saved, output = tmp_path / "before", tmp_path / "after"
    scan("--inventory", str(saved))
    rows = [json.loads(line) for line in saved.read_text().splitlines()]
    if bad == "duplicate":
        rows.insert(2, rows[2])
    if bad == "version":
        rows[0]["format_version"] = True
    if bad == "scope":
        rows[0]["scope"] = "files"
    if bad == "incomplete":
        rows[-1]["complete"] = False
    if bad == "size":
        rows[2]["files"] = "a" * 64 + "/-1"
    if bad == "counts":
        rows[-1]["refs"] = 2
    if bad == "extra":
        rows.append(rows[2])
    saved.write_text("\n".join(map(json.dumps, rows)) + ("" if bad == "truncated" else "\n"))
    assert scan("--compare", str(saved), "--inventory", str(output), code=2)["error"]
    assert not output.exists()


def test_no_overwrite_partial_or_cancelled_exports(cas, tmp_path, database, scan):
    saved = tmp_path / "before"
    tree = cas.tree()
    ref(cas, "p/lib/a", "a", tree)
    scan("--inventory", str(saved))
    data = saved.read_bytes()
    assert scan("--inventory", str(saved), code=2)["error"]
    assert saved.read_bytes() == data
    for root in (cas.directory, cas.directory.parent / "artifacts/refs"):
        assert scan("--inventory", str(root / "bad"), code=2)["error"]
        assert not (root / "bad").exists()
    output = tmp_path / "after"
    with Index(cas.directory, database) as index:

        def cancel():
            raise Cancelled("stop")

        with pytest.raises(Cancelled):
            bindings.save(output, {}, bindings.Observation({}, 0, {}), cancel)
        cas.path(tree).unlink()
        report = explore(index, compare=saved, inventory=output)
    assert not report["complete"] and report["comparison"] is None
    assert not output.exists() and not list(tmp_path.glob(".bst-inventory-*"))


@pytest.mark.parametrize("limit", ["MAX_REFS", "MAX_LINE", "MAX_BYTES"])
def test_inventory_limits_on_import_and_export(cas, tmp_path, scan, monkeypatch, limit):
    ref(cas, "p/lib/a", "a", cas.tree())
    ref(cas, "p/lib/b", "b", cas.tree())
    saved = tmp_path / "before"
    scan("--inventory", str(saved))
    monkeypatch.setattr(bindings, limit, 1)
    assert scan("--compare", str(saved), code=2)["error"]
    assert not scan("--inventory", str(tmp_path / "after"), code=2)["complete"]
    assert not (tmp_path / "after").exists()


def test_chain_inventory_and_limit_examples(cas, tmp_path, scan):
    a, b = trees(cas)
    base, next_scan = tmp_path / "first", tmp_path / "second"
    for key in "fedcba":
        ref(cas, f"p/lib/{key}", key, a)
    scan("--inventory", str(base))
    for key in "fedcba":
        ref(cas, f"p/lib/{key}", key, b)
    result = scan("--compare", str(base), "--inventory", str(next_scan))
    (change,) = result["comparison"]["changes"]
    assert change["changed_keys"] == 6 and change["changed_key_examples"] == [c * 64 for c in "abc"]
    assert scan("--compare", str(next_scan))["comparison"]["count"] == 0


def test_empty_inventory_counts_first_appearance(cas, tmp_path, scan):
    (cas.directory.parent / "artifacts/refs").mkdir(parents=True)
    before = tmp_path / "empty"
    scan("--inventory", str(before))
    ref(cas, "p/new/alias", "a", cas.tree())
    (change,) = scan("--compare", str(before))["comparison"]["changes"]
    assert change["state"] == "appeared" and change["added_keys"] == 1
    assert change["same_output_keys"] == 0


def test_text_distinguishes_changed_keys_with_matching_prefixes(cas, tmp_path, database, capsys, scan):
    from bst_tools.cas.reapi import Artifact

    a, b = trees(cas)
    keys = [f"{i:064x}" for i in (1, 2)]
    saved = tmp_path / "before"
    for tree in (a, b):
        for key in keys:
            path = ref(cas, f"p/lib/{key}", "a", tree)
            artifact = Artifact.FromString(path.read_bytes())
            artifact.strong_key = key
            path.write_bytes(artifact.SerializeToString())
        if tree == a:
            scan("--inventory", str(saved))
    args = ["explore", "--cas-directory", str(cas.directory), "--cas-index", str(database)]
    assert main([*args, "--compare", str(saved)]) == 0
    text = capsys.readouterr().out
    assert all(f"Changed key   {key}" in text for key in keys)


@pytest.mark.parametrize("sealed", [False, True])
def test_release_after_cache_deletion(tmp_path, cas, scan, sealed):
    import shutil

    from core.release_workflow import sbom, variant_exercise

    files = [("codec.dat", cas.put(b"codec-v1\n"), False), ("config", cas.put(b"defaults\n"), False)]
    share = cas.tree(files=files)
    usr = cas.tree(directories=[("share", share)])
    tree = cas.tree(directories=[("usr", usr)])
    ref(cas, "private/base/strong", "a", tree)
    ref(cas, "private/base/weak", "a", tree)
    ref(cas, "private/base/twin", "b", tree)
    ref(cas, "private/build-only/one", "a", build=tree)
    ref(cas, "private/missing/one", "a")
    inventory = tmp_path / "private-worker.jsonl"
    if sealed:
        result = scan("--worker", "private-worker", "--sequence", "3", "--observation", str(inventory))
    else:
        scan("--inventory", str(inventory))
    shutil.rmtree(cas.directory)
    shutil.rmtree(tmp_path / "artifacts")
    digest, size = tree.split("/")
    args, report = variant_exercise(tmp_path, inventory, {"sha256": digest, "size": int(size)})
    assert report["before"]["cas_variant"]["files_roots"] == 1

    if sealed:
        assert report["before"]["cas_variant"]["observation"]["id"] == result["observation"]["id"]

    for package in ("private/build-only", "private/missing"):
        args[args.index("--cas-variant") + 2] = package
        after = json.loads(sbom(tmp_path, *args, status=2))["after"]
        assert not after["starts"] and not after["matches"]
        # Observations omit refs with neither selected tree. Inventory v1 retains them.
        missing = "missing-cas-key" if sealed and package == "private/missing" else "missing-cas-files"
        assert missing in {gap["reason"] for gap in after["coverage"]["gaps"]}

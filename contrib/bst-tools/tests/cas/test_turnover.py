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
"""Observations describe what survived, independent of why it changed."""

import json
import shutil
import stat

import pytest
from jsonschema import Draft202012Validator

from bst_tools.cas import cli, observation
from bst_tools.cas.turnover import turnover
from bst_tree import api

from .test_explore import ref


@pytest.fixture
def capture(tmp_path, scan):
    def save(seq, *options, worker="worker-1", code=0):
        path = tmp_path / f"capture-{seq}.jsonl"
        report = scan(*options, "--worker", worker, "--sequence", str(seq), "--observation", str(path), code=code)
        if code:
            assert not path.exists() and "observation" not in report
        else:
            assert stat.S_IMODE(path.stat().st_mode) == 0o600
            assert report["observation"]["id"] == json.loads(path.read_bytes().splitlines()[-1])["id"]
        return path

    return save


def test_offline_round_trip_with_gap_after_removing_the_cache(cas, capture, capsys, monkeypatch):
    paths = []
    for number, name in enumerate("aba", 1):
        tree = cas.tree([("one", cas.put(name.encode() * 3), False)])
        ref(cas, "p/llvm/latest", name, tree)
        paths.append(capture(number))
    shutil.rmtree(cas.directory)
    shutil.rmtree(cas.directory.parent / "artifacts")
    monkeypatch.setattr(cli, "open_cas", lambda *_: pytest.fail("offline replay opened the CAS"))
    assert cli.main(["turnover", *map(str, paths), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    Draft202012Validator(api.report_schema("bst-cas", mode="turnover")).validate(report)
    assert report["known_intervals"] == 2 and report["missing_observations"] == 0
    assert [o["sequence"] for o in report["observations"]] == [1, 2, 3]
    assert all(o["started_ns"] <= o["finished_ns"] for o in report["observations"])
    (row,) = report["rows"]
    assert row["present"] == 3 and row["distinct_keys"] == 2 and row["incoming_bytes"] == 6
    assert row["peak_exclusive_bytes"] == 3
    assert row["new_bytes"] == row["new_sole_bytes"] == 6
    assert row["already_present_bytes"] == row["new_shared_bytes"] == 0
    for i, d in enumerate(row["deltas"]):
        assert d == report["intervals"][i]["delta"]
        assert d["added_bytes"] == d["lost_bytes"] == 3 and d["retained_bytes"] == 0
        assert d["added_keys"] == d["lost_keys"] == 1 and d["returned_keys"] == i
        assert d["lost_refs"] == d["added_refs"] == 0
    paths[1].unlink()
    gap = turnover(paths[::2])
    assert gap["missing_observations"] == 1 and gap["known_intervals"] == 0
    assert gap["intervals"][0]["delta"] is None
    for field in ("new_bytes", "new_sole_bytes", "new_shared_bytes", "already_present_bytes", "lost_keys"):
        assert gap["rows"][0][field] is None
    assert gap["rows"][0]["incoming_bytes"] is None and gap["rows"][0]["deltas"] == [None]
    assert cli.main(["turnover", *map(str, paths[::2])]) == 0
    text = capsys.readouterr().out
    assert "unknown" in text and "2/2" in text and "0/1" in text


def test_alias_cleanup_shared_bytes_and_filtered_export(cas, capture):
    shared = cas.put(b"common")
    first = cas.tree([("file", shared, False), ("duplicate", shared, True)])
    second = cas.tree([("file", shared, True), ("extra", cas.put(b"ef"), False)])
    weak = ref(cas, "p/a/weak", "a", first)
    strong = ref(cas, "p/a/strong", "a", first)
    ref(cas, "p/b/strong", "b", second, first)
    a = capture(1, "p/a", "--top", "1")
    weak.unlink()
    b = capture(2)
    strong.unlink()
    c = capture(3)
    report = turnover([a, b, c], pattern="p/a")
    assert report["matched"] == 1 and report["packages"] == 2
    (row,) = report["rows"]
    assert row["present"] == 2 and row["peak_exclusive_bytes"] == 0
    one, two = row["deltas"]
    assert one["new_bytes"] == one["already_present_bytes"] == 0
    assert one["lost_refs"] == 1 and one["lost_keys"] == one["lost_bytes"] == 0
    assert two["lost_keys"] == 1 and two["lost_bytes"] == 6
    for pair in report["intervals"]:
        assert pair["delta"]["retained_bytes"] == 8 and pair["delta"]["lost_bytes"] == 0
    assert turnover([a, b, c], sort="present", top=1)["rows"][0]["element"] == "p/b"
    assert turnover([a, b, c], sort="exclusive")["rows"][0]["peak_exclusive_bytes"] == 8


def test_rankings_shared_arrival_and_gap_resets_returns(cas, capture):
    root = cas.tree([("item", cas.put(b"12345"), False)])
    old = ref(cas, "p/x/key", "a", root)
    a = capture(1)
    old.unlink()
    b = capture(3)
    ref(cas, "p/x/key", "a", root)
    ref(cas, "p/y/key", "a", root)
    ref(cas, "p/y/second", "b", root)
    c = capture(4)
    report = turnover([a, b, c], sort="keys")
    y, x = report["rows"]
    assert y["distinct_keys"] == 2 and x["distinct_keys"] == 1
    assert y["incoming_bytes"] == x["incoming_bytes"] == 5
    assert x["deltas"][0] is None
    transition = report["intervals"][1]["delta"]
    assert transition["added_bytes"] == 5 and transition["added_keys"] == 3
    assert transition["returned_keys"] == 0


def test_scope_and_empty_captures(cas, capture):
    ref(cas, "p/tool/only-files", "a", cas.tree())
    a = capture(1, "--scope", "buildtree")
    b = capture(2, "--scope", "buildtree")
    assert turnover([a, b])["rows"] == []
    ref(cas, "p/tool/both", "", cas.tree(), cas.tree([("x", cas.put(b"y"), False)]))
    c = capture(3, "--scope", "buildtree")
    (row,) = turnover([a, b, c])["rows"]
    assert row["incoming_bytes"] == 1 and row["distinct_keys"] == 0 and row["present"] == 1
    assert not any(row["deltas"][0].values())


def test_order_identity_and_completion(cas, capture, monkeypatch):
    ref(cas, "p/item/key", "a", cas.tree())
    a, b = capture(1), capture(2)
    for paths in ([a], [a, a], [b, a], [a, capture(3, worker="other")], [a, capture(4, "--scope", "files")]):
        with pytest.raises(ValueError):
            turnover(paths)
    copy = a.with_suffix(".copy")
    shutil.copyfile(a, copy)
    with pytest.raises(ValueError, match="Duplicate"):
        turnover([a, copy])
    with monkeypatch.context() as m:
        m.setattr(observation, "MAX_BYTES", 128)
        with pytest.raises(ValueError, match="limit"):
            turnover([a, b])
    lines = b.read_bytes().splitlines(keepends=True)
    for bad in (
        lines[:-1],
        lines + [lines[-1]],
        [*lines[:-1], lines[-1][:-1]],
        [line.replace(b"p/item", b"p/edit") for line in lines],
        [line.replace(b'"complete":true', b'"complete":false') for line in lines],
    ):
        b.write_bytes(b"".join(bad))
        with pytest.raises(ValueError):
            turnover([a, b])


def test_capture_requires_worker_sequence_complete_scan_and_new_path(cas, scan, capture, tmp_path, capsys):
    body = cas.put(b"hello")
    ref(cas, "p/lib/a", "a", cas.tree([("a", body, False)]))
    path = capture(1)
    data = path.read_bytes()
    for args in (
        ["--worker", "one"],
        ["--observation", str(tmp_path / "new")],
        ["--observation", str(path), "--worker", "one", "--sequence", "2"],
        ["--observation", str(cas.directory / "bad"), "--worker", "one", "--sequence", "2"],
    ):
        assert (
            cli.main(
                ["explore", "--cas-directory", str(cas.directory), "--cas-index", str(tmp_path / "test.db"), *args]
            )
            == 2
        )
        capsys.readouterr()
    assert data == path.read_bytes()
    cas.path(body).unlink()
    capture(2, code=2)


def _rewrite(path, change):
    """Recompute the ID to test semantic checks independently of corruption detection."""
    import hashlib

    records = [json.loads(line) for line in path.read_bytes().splitlines()]
    change(records)
    footer = records.pop()
    body = b"".join(map(observation._line, records))
    footer["id"] = hashlib.sha256(body).hexdigest()
    path.write_bytes(body + observation._line(footer))


@pytest.mark.parametrize("case", ["root", "cache", "overlap", "sequence", "size", "missing_tree", "total"])
def test_invalid_observation_even_with_consistent_id(cas, capture, case):
    ref(cas, "p/tool/key", "a", cas.tree([("bin", cas.put(b"123"), True)]))
    a, b = capture(1), capture(2)

    def change(records):
        if case == "root":
            records[0]["refs_directory"] = "/another/refs"
        elif case == "cache":
            records[0]["cas_directory"] = "/another/cas"
        elif case == "overlap":
            records[0]["started_ns"] = 1
        elif case == "sequence":
            records[0]["sequence"] = 1
        elif case == "size":
            records[2]["members"][0] = records[2]["members"][0][:-1] + "4"
            records[-1]["unique_bytes"] = 4
        elif case == "missing_tree":
            records[3]["files"] = "f" * 64 + "/123"
        else:
            records[-1]["unique_bytes"] = 0

    _rewrite(b, change)
    with pytest.raises(ValueError):
        turnover([a, b])


def test_limits_and_offline_error_document(cas, capture, monkeypatch, capsys):
    from bst_tools.cas import turnover as module

    shared = cas.tree([("bin", cas.put(b"hi"), False)])
    ref(cas, "p/a/key", "a", shared)
    ref(cas, "p/b/key", "b", shared)
    a, b = capture(1), capture(2)
    for field in ("MAX_INPUT", "MAX_MEMBERSHIPS", "MAX_CELLS"):
        with monkeypatch.context() as m:
            m.setattr(module, field, 1)
            assert cli.main(["turnover", str(a), str(b), "--json"]) == 2
            error = json.loads(capsys.readouterr().out)
            assert error["complete"] is False and "rows" not in error
    with monkeypatch.context() as m:
        m.setattr(observation, "MAX_BYTES", 128)
        with pytest.raises(ValueError, match="limit"):
            from bst_tools.cas.explore import explore
            from bst_tools.cas.index import Index

            with Index(cas.directory, a.parent / "cap.db") as index:
                explore(index, capture=a.parent / "bad", worker="ci", sequence=3)
    assert not (a.parent / "bad").exists() and not list(a.parent.glob(".bst-observation-*"))


def test_new_arrivals_rank_before_larger_existing_transfers(cas, capture, capsys):
    old = cas.put(b"already present")
    common = cas.put(b"shared")
    sole = cas.put(b"x")
    previous = ref(cas, "p/source/key", "a", cas.tree([("original", old, False)]))
    a = capture(1)
    previous.unlink()
    ref(cas, "p/a/key", "b", cas.tree([("moved", old, False)]))
    ref(cas, "p/b/key", "a", cas.tree([("file", common, False)]))
    both = cas.tree([("file", common, False), ("sole", sole, False), ("again", sole, True)])
    ref(cas, "p/c/key", "c", both, both)
    ref(cas, "p/c/alias", "c", both)
    b = capture(2)

    assert turnover([a, b], top=1)["rows"][0]["element"] == "p/a"
    args = ["turnover", str(a), str(b), "--sort", "new"]
    assert cli.main([*args, "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    Draft202012Validator(api.report_schema("bst-cas", mode="turnover")).validate(report)
    c, shared, moved, removed = report["rows"]
    assert [r["element"] for r in report["rows"]] == ["p/c", "p/b", "p/a", "p/source"]
    assert c["new_bytes"] == 7 and c["new_sole_bytes"] == 1
    assert c["new_shared_bytes"] == shared["new_shared_bytes"] == 6
    assert moved["already_present_bytes"] == len(b"already present") and moved["new_bytes"] == 0
    assert removed["lost_keys"] == 1
    for row in report["rows"]:
        assert row["incoming_bytes"] == row["new_bytes"] + row["already_present_bytes"]
        assert row["new_bytes"] == row["new_sole_bytes"] + row["new_shared_bytes"]
    delta = report["intervals"][0]["delta"]
    assert delta["new_bytes"] == delta["added_bytes"] == 7
    assert delta["new_shared_bytes"] == 6 and delta["new_sole_bytes"] == 1
    assert turnover([a, b], sort="new", top=1)["rows"] == [c]
    filtered = turnover([a, b], pattern="p/b", sort="new")
    assert filtered["rows"] == [shared] and filtered["intervals"] == report["intervals"]
    assert cli.main(args) == 0
    assert "NEW SHARED" in capsys.readouterr().out


def test_changed_key_without_file_turnover_and_filtered_ranking(cas, capture, capsys):
    data = cas.put(b"identical")
    before = cas.tree([("old", data, False)])
    after = cas.tree([("new", data, True)])
    for name in ("p/large", "p/small"):
        ref(cas, name + "/stable", "a", before)
    a = capture(1)
    ref(cas, "p/small/stable", "a", after)
    b = capture(2)
    args = ["turnover", str(a), str(b), "--sort", "changed", "--top", "1"]
    assert cli.main([*args, "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    Draft202012Validator(api.report_schema("bst-cas", mode="turnover")).validate(report)
    (row,) = report["rows"]
    assert row["element"] == "p/small" and row["changed_keys"] == 1
    (delta,) = row["deltas"]
    assert delta["changed_key_examples"] == ["a" * 64]
    assert delta["files_changed_keys"] == delta["changed_keys"] == delta["rebound_refs"] == 1
    assert delta["added_keys"] == delta["lost_keys"] == delta["new_bytes"] == delta["lost_bytes"] == 0
    assert delta["retained_bytes"] == len(b"identical")
    assert report["intervals"][0]["delta"]["changed_keys"] == 1
    assert "changed_key_examples" not in report["intervals"][0]["delta"]
    assert turnover([a, b], pattern="p/large")["intervals"] == report["intervals"]
    assert cli.main(args) == 0
    assert "Changed key   " + "a" * 64 in capsys.readouterr().out
    gap = turnover([a, capture(3)], sort="changed")
    assert all(r["changed_keys"] is None and r["deltas"] == [None] for r in gap["rows"])


@pytest.mark.parametrize("scope", ["all", "files", "buildtree"])
def test_observation_binding_counts_match_inventory(cas, scan, capture, tmp_path, scope):
    a, b = [cas.tree([("bin", cas.put(blob), False)]) for blob in (b"aa", b"bb")]
    ref(cas, "p/multi/one", "a", a, a)
    ref(cas, "p/multi/two", "a", b, b)
    ref(cas, "p/only/build", "b", a, a)
    ref(cas, "p/twin/one", "c", a, a)
    ref(cas, "p/anon/unknown", "", a, a)
    opts = ["--scope", scope]
    baseline = tmp_path / "inventory.jsonl"
    scan(*opts, "--inventory", str(baseline))
    first = capture(1, *opts)
    ref(cas, "p/multi/one", "a", a, b)
    ref(cas, "p/multi/two", "a", b, a)
    ref(cas, "p/only/build", "b", a, b)
    ref(cas, "p/twin/two", "d", a, a)
    ref(cas, "p/anon/unknown", "", b, b)
    second = capture(2, *opts)
    result = turnover([first, second])
    rows = {r["element"]: r["deltas"][0] for r in result["rows"]}
    assert rows["p/anon"]["changed_keys"] == 0 and rows["p/anon"]["rebound_refs"] == 1
    assert rows["p/only"]["buildtree_only_keys"] == (1 if scope == "all" else None)
    assert rows["p/multi"]["pairing_only_keys"] == (1 if scope == "all" else None)
    assert rows["p/twin"]["same_output_keys"] == (None if scope == "buildtree" else 1)
    for expected in scan(*opts, "--compare", str(baseline))["comparison"]["changes"]:
        delta = rows[expected["element"]]
        for field in (
            "changed_keys",
            "files_changed_keys",
            "buildtree_changed_keys",
            "buildtree_only_keys",
            "pairing_only_keys",
            "same_output_keys",
            "rebound_refs",
            "added_keys",
            "lost_keys",
        ):
            assert delta[field] == expected[field]
        assert delta.get("changed_key_examples", []) == expected["changed_key_examples"]

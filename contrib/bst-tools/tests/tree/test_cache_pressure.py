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
"""One real replay path for cache audit and terminal review."""

import hashlib
import json
import sqlite3
import sys
from contextlib import closing
from types import SimpleNamespace

import pytest

from bst_tools.cas.observation import save
from bst_tools.tree import cache_audit, review
from bst_tools.tree.cache_pressure import Pressure
from bst_tools.tree.review_tui import ReviewApp

from .test_cache_audit import A, B, job, pair
from .test_contracts import check
from .test_review import detail
from .test_semantic import graph

LLVM = "toolchain/llvm.bst"
LIB = "sdk.bst:lib.bst"
CLANG = "clang.bst"
MAPPING = {LLVM: "p/toolchain-llvm", LIB: "sdk/lib", CLANG: "p/clang", "shared.bst": "p/shared"}


def capture(path, seq, items):
    packages, trees = {}, {}
    with closing(sqlite3.connect("")) as db:
        db.execute("CREATE TABLE files(tree,digest,size)")
        for package, key, content in items:
            root = hashlib.sha256(content.encode()).hexdigest() + "/12"
            if root not in trees:
                trees[root] = len(trees)
                for blob in set(content):
                    db.execute(
                        "INSERT INTO files VALUES (?,?,?)", (trees[root], hashlib.sha256(blob.encode()).digest(), 10)
                    )
            packages.setdefault(package, {})[package + "/" + (key or "weak")] = (key, (trees[root], None))
        inv = SimpleNamespace(trees=trees, db=db, index=SimpleNamespace(check=lambda: None))
        header = {
            "worker": "ci",
            "scope": "files",
            "cas_directory": "/cache/cas",
            "refs_directory": "/cache/refs",
            "sequence": seq,
            "started_ns": seq * 10,
            "finished_ns": seq * 10 + 1,
        }
        save(path, header, inv, packages, 10 * len(set("".join(c for _, _, c in items))))


def series(root, *, recovery=None, plugin=False, collision=False, cleanup=False, unchanged=False, unkeyed=False):
    root.mkdir(exist_ok=True)
    data = {
        "format_version": 1,
        "worker": "ci",
        "project": "p",
        "artifacts": MAPPING.copy(),
        "observations": [],
        "runs": [],
    }
    stable = [("p/shared", A, "s")]
    if unkeyed:
        stable.append(("p/unrelated", "", "u"))
    victim = ("sdk/lib", A, "s")
    first = ("p/toolchain-llvm", A, "sa")
    second = ("p/toolchain-llvm", B, "sa" if unchanged else "sabc")
    writers = [first] if cleanup else [first, second, ("p/clang", A, "sx")]
    steps = [[victim], [victim, first], writers, [*writers, victim], [*writers, victim]]
    for i, items in enumerate(steps, 1):
        path = root / f"{i}.jsonl"
        capture(path, i, stable + items)
        data["observations"].append(path.name)
    messages = [
        job(LLVM),
        "" if cleanup else job(LLVM, B) + job(CLANG),
        job(LIB, elapsed="00:00:17") if recovery is None else recovery,
        job(LLVM, A),
    ]
    for i, message in enumerate(messages, 1):
        g = graph({}, targets=list(MAPPING), extra=["toolchain-llvm.bst"] if collision else [])
        g.metadata.update(project="p", bst_version="2.8.2", options={}, plugins_sha256=B if plugin and i > 2 else A)
        for name, node in g.nodes.items():
            node["key"] = B if name == LLVM and i == 2 else A
        snap, log = pair(root, i, g, message)
        data["runs"].append({"snapshot": snap.name, "log": log.name, "from_sequence": i, "to_sequence": i + 1})
    return data


def write(root, data):
    path = root / "pressure.json"
    path.write_text(json.dumps(data))
    return str(path)


def analyze(root, data):
    inputs = Pressure(write(root, data))
    return cache_audit.audit(inputs.pairs, pressure=inputs)


def test_overlapping_growth_and_later_return_count_once(tmp_path, capsys):
    path = write(tmp_path, series(tmp_path, unkeyed=True))
    assert cache_audit.main(["--pressure", path, "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    check("bst-cache-audit", report)
    pressure = report["pressure"]
    assert pressure["causation"] == "unknown"
    pair = pressure["intervals"][1]
    assert pair["before_id"] == pressure["observations"][1]["id"]
    assert pair["after_id"] == pressure["observations"][2]["id"]
    assert pair["delta"]["lost_bytes"] == 0
    assert {g["package"] for g in pair["growth"]} == {"p/toolchain-llvm", "p/clang"}
    assert all(g["other_rebuild_seconds"] == 17 and g["other_lost_keys"] == 1 for g in pair["growth"])
    assert sorted(g["events"] for g in pair["growth"]) == [["2.1"], ["2.2"]]
    (loss,) = pair["losses"]
    assert loss["element"] == LIB and loss["key"] == A and loss["event"] == "3.1"
    assert loss["return_sequence"] == 4 and loss["rebuild_seconds"] == 17
    summary = pressure["summary"]
    assert summary["rebuild_seconds"] == 17 and summary["rebuilds"] == 1
    assert summary["builds"] == 5 and summary["build_seconds"] == 25
    assert summary["different_key"] == summary["repeat"] == 1 and summary["first_build"] == 3
    assert "eviction cause unknown" in cache_audit.render(report)


@pytest.mark.parametrize(
    "reason",
    [
        "key_prefix",
        "key_mismatch",
        "missing_mapping",
        "conflicting_context",
        "name_collision",
        "multiple_successes",
        "mapping_conflict",
    ],
)
def test_uncertain_job_excluded(tmp_path, reason):
    text = {"key_prefix": job(LIB, A[:8]), "key_mismatch": job(LIB, B), "multiple_successes": job(LIB) * 2}.get(reason)
    data = series(tmp_path, recovery=text, plugin=reason == "conflicting_context")
    if reason == "missing_mapping":
        del data["artifacts"][LIB]
    if reason == "mapping_conflict":
        data["artifacts"][LIB] = "sdk/wrong"
    if reason == "name_collision":
        data["artifacts"]["other.bst:lib.bst"] = "sdk/lib"
    report = analyze(tmp_path, data)
    result = report["pressure"]
    assert "uncertain_pressure" in report["issues"]
    assert report["runs"][2]["jobs"][0]["pressure"]["reason"] == reason
    assert result["summary"]["rebuild_seconds"] == 0
    assert result["intervals"][1]["losses"][0]["rebuild_seconds"] is None


def test_pull_and_unchanged_outputs(tmp_path):
    result = analyze(tmp_path, series(tmp_path, recovery=job(LIB, action="pull"), unchanged=True))["pressure"]
    pair = result["intervals"][1]
    assert [g["package"] for g in pair["growth"]] == ["p/clang"]
    assert pair["losses"][0]["return_kind"] == "pull"
    assert result["summary"]["new_rebuilds"] == result["summary"]["new_rebuild_seconds"] == 0
    assert result["summary"]["pull"] == 1 and result["summary"]["pull_seconds"] == 2
    assert result["summary"]["different_key"] == 1 and result["summary"]["rebuild_seconds"] == 0


def test_manual_cleanup_and_unverified_return(tmp_path):
    result = analyze(tmp_path, series(tmp_path, cleanup=True))["pressure"]
    pair = result["intervals"][1]
    assert pair["growth"] == [] and pair["losses"][0]["rebuild_seconds"] == 17
    assert result["summary"]["rebuild_seconds"] == 0
    result = analyze(tmp_path / "external", series(tmp_path / "external", recovery=""))["pressure"]
    assert result["intervals"][1]["losses"][0]["return_kind"] == "unverified"
    assert result["summary"]["rebuild_seconds"] == 0


def test_gap_and_invalid_bindings(tmp_path):
    data = series(tmp_path)
    data["observations"].pop(3)
    del data["runs"][2:]
    result = analyze(tmp_path, data)
    assert "pressure_gap" in result["issues"]
    assert result["pressure"]["intervals"][-1]["delta"] is None
    assert result["pressure"]["ranking"]["known_intervals"] == 2
    assert result["pressure"]["summary"]["new_rebuilds"] == 0
    data["worker"] = "other"
    with pytest.raises(ValueError, match="worker"):
        analyze(tmp_path, data)
    data["worker"] = "ci"
    data["runs"].pop()
    with pytest.raises(ValueError, match="Bind every"):
        analyze(tmp_path, data)
    data["runs"] *= 2
    with pytest.raises(ValueError, match="Duplicate input log"):
        analyze(tmp_path, data)


async def test_offline_review_uses_same_pressure_report(tmp_path, monkeypatch, capsys):
    path = write(tmp_path, series(tmp_path))
    assert cache_audit.main(["--pressure", path, "--json"]) == 0
    expected = json.loads(capsys.readouterr().out)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    apps = []
    monkeypatch.setattr(ReviewApp, "run", lambda app: apps.append(app))
    assert review.main(["--pressure", path]) == 0
    app = apps[0]
    assert app.series.report["pressure"] == expected["pressure"]
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause()
        await pilot.press("down")
        await pilot.pause()
        assert "Ranked by new bytes" in detail(app)
        assert "Growth p/toolchain-llvm" in detail(app)
        assert "job 3.1" in " ".join(detail(app).split()), detail(app)


def test_unmapped_normalized_sibling_and_missing_post_key(tmp_path):
    data = series(tmp_path, collision=True)
    report = analyze(tmp_path, data)
    assert report["runs"][0]["jobs"][0]["pressure"]["reason"] == "name_collision"
    (tmp_path / "4.jsonl").unlink()
    capture(tmp_path / "4.jsonl", 4, [("p/shared", A, "s")])
    report = analyze(tmp_path, data)
    assert report["runs"][2]["jobs"][0]["pressure"]["reason"] == "key_not_observed"
    assert report["pressure"]["summary"]["rebuilds"] == 0


def test_context_change_and_simultaneous_writers(tmp_path):
    data = series(tmp_path)
    run = data["runs"][2]
    copy = tmp_path / "second.log"
    copy.write_text((tmp_path / run["log"]).read_text())
    data["runs"].insert(3, {**run, "log": copy.name})
    report = analyze(tmp_path, data)
    assert report["pressure"]["summary"]["rebuild_seconds"] == 0
    assert report["runs"][2]["jobs"][0]["pressure"]["reason"] == "multiple_successes"
    data["runs"].pop(3)
    path = tmp_path / run["snapshot"]
    snap = json.loads(path.read_text())
    snap["metadata"]["options"] = {"arch": "other"}
    path.write_text(json.dumps(snap))
    report = analyze(tmp_path, data)
    assert report["pressure"]["context"] == "conflicting"
    assert report["pressure"]["summary"]["build_seconds"] == 0


def _rewrite(root, seq, items):
    path = root / f"{seq}.jsonl"
    path.unlink()
    capture(path, seq, items)


@pytest.mark.parametrize("extra", ["", "z"])
def test_a41_existing_bytes_and_one_shared_arrival(tmp_path, extra, capsys):
    data = series(tmp_path)
    for seq in range(1, 6):
        items = [("p/shared", A, "sabcx")]
        if seq != 3:
            items.append(("sdk/lib", A, "s"))
        if seq >= 2:
            items.append(("p/toolchain-llvm", A, "sa"))
        if seq >= 3:
            items.extend([("p/toolchain-llvm", B, "sabc" + extra), ("p/clang", A, "sx" + extra)])
        _rewrite(tmp_path, seq, items)
    path = write(tmp_path, data)

    def ranking(*options):
        assert cache_audit.main(["--pressure", path, "--json", *options]) == 0
        report = json.loads(capsys.readouterr().out)
        check("bst-cache-audit", report)
        ids = {j["pressure"]["package"]: j["pressure"]["id"] for j in report["runs"][1]["jobs"]}
        for row in report["pressure"]["ranking"]["rows"]:
            for item in row["arrivals"]:
                if item["to_sequence"] == 3:
                    assert item["events"] == [ids[row["element"]]]
        return report["pressure"]

    result = ranking()
    summary = result["summary"]
    assert summary["rebuild_seconds"] == 17
    assert summary["new_rebuilds"] == int(bool(extra))
    assert summary["new_rebuild_seconds"] == (17 if extra else 0)
    assert summary["new_bytes"] == summary["new_shared_bytes"] == (10 if extra else 0)
    assert summary["new_sole_bytes"] == 0
    assert [p["delta"]["added_bytes"] for p in result["intervals"]] == [0, 10 if extra else 0, 0, 0]
    rows = result["ranking"]["rows"]
    for name in ("p/toolchain-llvm", "p/clang"):
        row = next(item for item in rows if item["element"] == name)
        assert row["new_bytes"] == row["new_shared_bytes"] == (10 if extra else 0)
        assert row["already_present_bytes"] == (40 if name.endswith("llvm") else 20)
        assert row["other_rebuild_seconds"] == (17 if extra else 0)
        item = row["arrivals"][-1]
        assert item["to_sequence"] == 3 and item["already_present_bytes"] == 20
        assert result["intervals"][1]["losses"][0]["event"] == "3.1"
    assert ranking("--top", "1")["ranking"]["rows"] == rows[:1]
    llvm = ranking("--pattern", "*llvm", "--top", "1")
    assert llvm["ranking"]["rows"] == [next(r for r in rows if r["element"].endswith("llvm"))]
    for filtered in (llvm, ranking("--pattern", "none")):
        assert filtered["summary"] == summary and filtered["intervals"] == result["intervals"]


def test_equal_size_replacement_includes_other_rebuild_but_excludes_own(tmp_path):
    data = series(tmp_path)
    for seq in (3, 4, 5):
        # The old LLVM key and the library key disappear together. The
        # library returns in run 3, then the original LLVM key in run 4.
        items = [("p/shared", A, "s"), ("p/toolchain-llvm", B, "sb")]
        if seq > 3:
            items.append(("sdk/lib", A, "s"))
        if seq == 5:
            items.append(("p/toolchain-llvm", A, "sa"))
        _rewrite(tmp_path, seq, items)
    result = analyze(tmp_path, data)["pressure"]
    assert result["intervals"][1]["growth"] == []
    llvm = result["ranking"]["rows"][0]
    assert llvm["element"] == "p/toolchain-llvm"
    assert llvm["present"] == 4 and llvm["distinct_keys"] == 2 and llvm["lost_keys"] == 1
    change = llvm["arrivals"][1]
    assert change["added_bytes"] == change["lost_bytes"] == change["new_sole_bytes"] == 10
    assert llvm["other_rebuild_seconds"] == 17 and llvm["other_lost_keys"] == 1
    assert result["summary"]["rebuilds"] == 0
    assert result["summary"]["new_rebuilds"] == 1 and result["summary"]["new_rebuild_seconds"] == 17


def test_limits_and_filters_are_independent_of_pressure_matching(tmp_path, monkeypatch, capsys):
    from bst_tools.cas import turnover

    path = write(tmp_path, series(tmp_path))
    assert cache_audit.main(["--pattern", "*", "--run", "s", "l"]) == 2
    assert "--pressure" in capsys.readouterr().err
    monkeypatch.setattr(turnover, "MAX_CELLS", 4)
    assert cache_audit.main(["--pressure", path, "--all"]) == 2
    assert "--top" in capsys.readouterr().err
    assert cache_audit.main(["--pressure", path, "--top", "1"]) == 0
    assert "jobs 1 · 17s counted once" in capsys.readouterr().out
    monkeypatch.setattr(turnover, "MAX_CHANGES", 1)
    assert cache_audit.main(["--pressure", path, "--pattern", "none"]) == 2
    assert "change limit" in capsys.readouterr().err

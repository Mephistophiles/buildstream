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
"""Required destinations are pinned separately from assembly claims."""

import hashlib
import json

import pytest

from bst_tools.tree import sbom_cli
from bst_tree.api import ReleaseInputs, compare_releases

from .test_contracts import check
from .test_release import identity, save
from .test_release_compare import assembled_args, assembled_pair, collection, run
from .test_sbom_index import snapshot


def expected(side, path="/x", **extra):
    scope = side[0]
    return save(
        scope.parent / "required.json",
        {
            "format_version": 1,
            "scope_sha256": hashlib.sha256(scope.read_bytes()).hexdigest(),
            "paths": [{"output": "sdk:img", "path": path, **extra}],
        },
    )


def omit(side):
    plan = json.loads(side[2].read_text())
    plan["steps"].pop()
    return (*side[:2], save(side[2].parent / "partial.json", plan))


def test_absent_required_file_is_a_finding_without_a_route(tmp_path, capsys):
    old = assembled_pair(tmp_path / "old", target=None)
    new = assembled_pair(tmp_path / "new", target=None)
    path = expected(new)
    args = assembled_args(old, new) + ["--after-expectations", str(path)]
    result = run(capsys, args, 1)
    assert result["coverage"] == {"complete": True, "gaps": []}
    assert result["changes"] == []
    assert result["policy"]["findings"] == [
        {"policy": "required-path-absent", "side": "after", "output": "sdk:img", "path": "/x"}
    ]
    assert sbom_cli.main(args) == 1
    assert "required-path-absent   sdk:img   after   '/x'" in capsys.readouterr().out
    # A truncated inventory cannot prove a policy violation.
    limited = run(capsys, args + ["--max-entries", "1", "--require-complete"], 2)
    assert not limited["policy"]["findings"]
    assert limited["expectations"]["after"]["paths"][0]["reason"] == "missing-inventory"


def test_replacement_and_documented_generation_are_not_selected_provider_routes(tmp_path, capsys):
    old = assembled_pair(tmp_path / "old")
    new = assembled_pair(tmp_path / "new", replacement=True)
    args = assembled_args(old, new) + ["--after-expectations", str(expected(new)), "--require-complete"]
    report = run(capsys, args)
    (row,) = report["expectations"]["after"]["paths"]
    assert row["reason"] == "verified-replacement" and row["step"] == 2
    assert report["changes"][0]["changes"] == ["removed"]
    assert report["after"]["matches"] == []

    partial = omit(old)
    generated = dict(identity(b"one"), reason="Produced by packaging rule 14")
    path = expected(partial, generated=generated)
    args = assembled_args(old, partial) + ["--after-expectations", str(path), "--require-complete"]
    result = run(capsys, args)
    (row,) = result["expectations"]["after"]["paths"]
    assert row["reason"] == "documented-generated" and row["generated"] == generated
    assert result["after"]["matches"] == [] and result["changes"][0]["changes"] == ["removed"]
    assert sbom_cli.main(args) == 0
    assert generated["reason"] in capsys.readouterr().out
    assert sbom_cli.main(assembled_args(old, old) + ["--after-expectations", str(path)]) == 2
    assert "also has an assembly writer" in capsys.readouterr().err


def test_unknown_origin_and_absence_are_independent(tmp_path, capsys):
    old = omit(assembled_pair(tmp_path / "old"))
    new = assembled_pair(tmp_path / "new", target=None)
    args = assembled_args(old, new) + [
        "--before-expectations",
        str(expected(old)),
        "--after-expectations",
        str(expected(new)),
        "--require-complete",
    ]
    report = run(capsys, args, 2)
    assert report["coverage"]["gaps"] == [
        {"side": "before", "record": "sdk:img", "path": "/x", "reason": "unmapped-destination"}
    ]
    assert report["policy"]["findings"][0]["side"] == "after"
    assert run(capsys, args + ["--index", str(tmp_path / "cache.db")], 2) == report


def test_unavailable_output_and_stale_index_do_not_establish_absence(tmp_path, capsys):
    before = assembled_pair(tmp_path / "before")
    after = assembled_pair(tmp_path / "after", target="/z")
    db = tmp_path / "index"
    pins = expected(after, "/z")
    flags = ["--after-expectations", str(pins), "--require-complete"]
    args = assembled_args(before, after) + flags
    indexed = ["--index", str(db)]
    assert run(capsys, args) == run(capsys, args + indexed)
    assert sbom_cli.main(args + indexed + ["--index-stats", "--json"]) == 0
    assert json.loads(capsys.readouterr().err)["imported"] == 0
    missing = (after[0], after[1][:-1], after[2])
    args = assembled_args(before, missing) + flags
    result = run(capsys, args, 2)
    assert result == run(capsys, args + indexed, 2)
    assert result["expectations"]["after"]["paths"][0]["reason"] == "missing-output"
    assert not result["policy"]["findings"]
    assert sbom_cli.main(args + ["--index", str(before[1][0][1] / "unsafe.db")]) == 2


def test_invalid_scope_or_ambiguous_bindings_leave_index_unchanged(tmp_path, capsys):
    old = assembled_pair(tmp_path / "old")
    new = omit(assembled_pair(tmp_path / "new", target="/z"))
    db = tmp_path / "review.db"
    run(capsys, assembled_args(old, old) + ["--index", str(db)])
    saved = snapshot(db)
    args = assembled_args(old, new) + ["--index", str(db)]
    stale = expected(old)
    assert sbom_cli.main(args + ["--after-expectations", str(stale)]) == 2
    assert "stale expectations scope" in capsys.readouterr().err
    pins = expected(new, "/z")
    flag = ["--after-expectations", str(pins)]
    assert sbom_cli.main(args + flag * 2) == 2
    data = json.loads(pins.read_text())
    valid = data["paths"][0]
    for rows in (
        [],
        [valid, valid],
        [dict(valid, output="img")],
        [dict(valid, output="unknown:img")],
        [dict(valid, path="relative")],
        [dict(valid, path="/a/../z")],
        [dict(valid, path="//z")],
        [dict(valid, generated=dict(identity(b"wrong"), reason="generated"))],
        [dict(valid, generated=dict(identity(b"one"), reason=" "))],
    ):
        save(pins, dict(data, paths=rows))
        assert sbom_cli.main(args + flag) == 2
        assert snapshot(db) == saved
    no_plan = ReleaseInputs(*old[:2], expectations=stale)
    with pytest.raises(ValueError, match="require assembly"):
        compare_releases(no_plan, no_plan, output="base:img")


def test_same_alias_in_different_scopes_and_nonassembly_index(tmp_path, capsys):
    old = ReleaseInputs(*collection(tmp_path / "old"))
    new = ReleaseInputs(*collection(tmp_path / "new", name="moved"))
    result = compare_releases(old, new, output="base:img")
    assert "expectations" not in result
    for _ in range(2):
        assert compare_releases(old, new, output="base:img", index=tmp_path / "review.db") == result
    check("bst-sbom", result)
    with pytest.raises(ValueError, match="outside release"):
        compare_releases(old, new, output="base:img", index=new.bundles[-1][1] / "index.db")


def test_unverified_last_write_masks_predecessor_and_matching_bytes(tmp_path, capsys):
    old = assembled_pair(tmp_path / "old")
    new = assembled_pair(tmp_path / "new", replacement=True)
    plan = json.loads(new[2].read_text())
    plan["steps"][-1]["sources"][0]["sha256"] = "0" * 64
    save(new[2], plan)
    args = assembled_args(old, new) + ["--after-expectations", str(expected(new)), "--require-complete"]
    result = run(capsys, args, 2)
    assert result["expectations"]["after"]["paths"][0]["reason"] == "unmapped-destination"
    assert result["changes"][0]["changes"] == ["missing-evidence"]
    assert result["policy"]["findings"] == []
    assert [r["status"] for r in result["after"]["assembly"]["history"]][-2:] == ["replaced", "source-mismatch"]


def test_without_expectations_both_omitted_remain_out_of_scope(tmp_path, capsys):
    partial = omit(assembled_pair(tmp_path / "partial"))
    args = assembled_args(partial, partial)
    original = run(capsys, args + ["--require-complete"])
    assert original["changes"] == [] and original["coverage"]["complete"] and "expectations" not in original
    report = run(capsys, args + ["--after-expectations", str(expected(partial))])
    assert report["coverage"]["gaps"] == [
        {"reason": "unmapped-destination", "record": "sdk:img", "side": "after", "path": "/x"}
    ]
    assert report["policy"]["findings"] == []

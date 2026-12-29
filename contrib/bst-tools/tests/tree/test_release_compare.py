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
"""Release gates must distinguish missing evidence from evidence of removal."""

import hashlib
import json

import pytest

from bst_tools.tree import release_scope, sbom_cli
from bst_tools.tree.sbom import analyze

from . import test_sbom
from .test_assembly import products
from .test_containment import pack
from .test_contracts import check
from .test_release import save
from .test_release_scope import declaration, publish

evidence = test_sbom.evidence


def collection(root, *, repo="platform/base", rev="a", name="old", variant="arm64", verified=True, metadata=None):
    root.mkdir()
    data = pack([("binary", b"package")])
    publish(root, "base", repo, data, rev=rev, metadata=metadata)
    dep = declaration(repo, "base", data, rev=rev)
    image = pack([(name, data)] if name else [("unknown", b"other")])
    publish(
        root,
        "sdk",
        "sdk",
        image,
        inputs=[dep],
        files=[("dep", root / "base.tar")] if verified else [],
        variant=variant,
    )
    bundles = [(n, root / n) for n in ("base", "sdk")]
    return save(root / "scope.json", release_scope.make_scope(bundles)), bundles


def arguments(before, after, output="base:img"):
    args = ["--compare-releases", str(before[0]), str(after[0])]
    for side, (_, bundles) in zip(("before", "after"), (before, after)):
        for name, directory in bundles:
            args.extend(["--" + side + "-bundle", name, str(directory)])
    return args + ["--output", output]


def run(capsys, argv, status=0):
    assert sbom_cli.main([*argv, "--format", "json"]) == status
    result = json.loads(capsys.readouterr().out)
    check("bst-sbom", result)
    assert result["policy"]["status"] == status
    return result


def test_new_relocated_removed_and_reordered(tmp_path, capsys):
    before = collection(tmp_path / "a")
    after = collection(tmp_path / "b", name="new")
    empty = collection(tmp_path / "c", name=None)
    gates = ["--fail-on-new", "--require-complete"]
    result = run(capsys, arguments(before, after) + gates)
    (row,) = result["changes"]
    assert row["changes"] == ["relocated"]
    assert row["before"]["file"] == "/old" and row["after"]["file"] == "/new"
    assert row["before"]["routes"][0]["verified"]
    after[1].reverse()
    assert result == run(capsys, arguments(before, after) + gates)
    added = run(capsys, arguments(empty, before) + gates, 1)
    assert added["changes"][0]["changes"] == ["new-consumer"]
    assert added["policy"]["findings"] == [{"change": 0, "policy": "new-inclusion"}]
    assert run(capsys, arguments(before, empty) + gates)["changes"][0]["changes"] == ["removed"]
    assert run(capsys, arguments(empty, before))["policy"]["findings"] == []


@pytest.mark.parametrize("repin", [False, True])
def test_lost_consumer_never_resolved(tmp_path, capsys, repin):
    before = collection(tmp_path / "a")
    path, bundles = collection(tmp_path / "b")
    bundles.pop()
    if repin:
        save(path, release_scope.make_scope(bundles))
    args = arguments(before, (path, bundles))
    for options, status in (
        ([], 0),
        (["--require-complete"], 2),
        (["--forbid-provider", "platform/base"], 2),
    ):
        result = run(capsys, args + options, status)
        assert not result["coverage"]["complete"]
        assert result["changes"][0]["changes"] == ["missing-evidence"]
        assert result["changes"][0]["before"]["routes"]
        assert result["changes"][0]["after"] is None
        assert not result["policy"]["findings"]
    assert sbom_cli.main(args) == 0
    text = capsys.readouterr().out
    assert "missing evidence" in text and "sdk:img" in text and "verified import sdk:dep" in text


def test_provider_provenance_and_unverified(tmp_path, capsys):
    before = collection(tmp_path / "a")
    after = collection(tmp_path / "b", repo="external/base")
    revised = collection(tmp_path / "c", rev="c")
    unverified = collection(tmp_path / "d", verified=False)
    deny = ["--forbid-provider", "external/base"]
    result = run(capsys, arguments(before, after) + deny, 1)
    (row,) = result["changes"]
    assert row["before"]["sha256"] == row["after"]["sha256"]
    assert row["changes"] == ["provider-changed", "provenance-changed"]
    assert result["policy"]["findings"][0]["repository"] == "external/base"
    assert run(capsys, arguments(before, revised) + deny)["changes"][0]["changes"] == ["provenance-changed"]
    report = run(
        capsys,
        arguments(before, unverified) + ["--forbid-provider", "platform/base"],
        2,
    )
    assert not report["policy"]["findings"]
    assert "missing-evidence" in report["changes"][0]["changes"]


def test_architecture_and_stale_bundle(tmp_path, capsys):
    before = collection(tmp_path / "a")
    after = collection(tmp_path / "b", variant="x86_64", name=None)
    args = arguments(before, after)
    result = run(capsys, [*args, "--fail-on-new"], 2)
    assert result["coverage"]["gaps"] == [{"record": "sdk:img", "reason": "variant-drift"}]
    assert result["changes"][0]["changes"] == ["missing-evidence"]
    after[1][-1] = before[1][-1]
    result = run(capsys, arguments(before, after), 2)
    assert not result["coverage"]["complete"]


def test_loader_drift_and_native_assembly_witness(tmp_path, evidence, capsys):
    image, elf, opts, _ = evidence
    sides, flags = [], []
    for side in ("before", "after"):
        root = tmp_path / side
        root.mkdir()
        if side == "after":
            elf["profile"]["default_dirs"] = ["/opt"]
        native = save(root / "analysis.json", analyze(image, elf=test_sbom.stream(elf), **opts))
        (scope, bundles, plan), _ = products(root, evidence, native)
        sides.append((scope, bundles))
        flags.extend(
            [
                f"--{side}-assembly",
                str(plan),
                f"--{side}-report",
                "media:img",
                str(native),
            ]
        )
    args = arguments(*sides, "codec:img") + flags + ["--member", "decode.o", "--require-complete"]
    result = run(capsys, args, 2)
    assert {"reason": "profile-drift", "record": "media:img"} in result["coverage"]["gaps"]
    assert result["after"]["assembly"]["history"][0]["members"][0]["member"] == "decode.o"


def test_invalid_options_and_bound_spdx(tmp_path, capsys):
    side = collection(tmp_path / "a")
    args = arguments(side, side)
    for extra in (
        ["--check"],
        ["--upstream"],
        ["--native-output", str(tmp_path / "unexpected.json")],
        ["--before-assembly", "a"],
        ["--relation", "declared"],
    ):
        assert sbom_cli.main(args + extra) == 2
        assert not capsys.readouterr().out
    path = tmp_path / "native.json"
    export = [
        "--image",
        str(tmp_path / "a/sdk.tar"),
        "--native-output",
        str(path),
        "--format",
        "spdx-json",
    ]
    assert sbom_cli.main(export) == 0
    doc = json.loads(capsys.readouterr().out)
    raw = path.read_bytes()
    check("bst-sbom", json.loads(raw))
    assert hashlib.sha256(raw).hexdigest() in doc["comment"]
    assert "#/files/0" in doc["relationships"][1]["comment"]
    assert sbom_cli.main(export) == 2
    assert path.read_bytes() == raw


def test_multiple_architectures_and_equal_unverified_origins(tmp_path, capsys):
    scope, bundles = collection(tmp_path / "a")
    root = scope.parent
    data = (root / "base.tar").read_bytes()
    publish(root, "mirror", "other/base", data)
    publish(
        root,
        "sdk_x86",
        "sdk",
        (root / "sdk.tar").read_bytes(),
        variant="x86_64",
        inputs=[declaration("platform/base", "base", data)],
        files=[("dep", root / "base.tar")],
    )
    bundles.extend((n, root / n) for n in ("sdk_x86", "mirror"))
    save(scope, release_scope.make_scope(bundles))
    args = arguments((scope, bundles), (scope, bundles))[:-2] + ["--digest", hashlib.sha256(data).hexdigest()]
    result = run(capsys, args + ["--forbid-provider", "other/base"])
    assert [r["output"] for r in result["changes"]] == ["sdk:img", "sdk_x86:img"]
    for row in result["changes"]:
        assert row["changes"] == ["unchanged"]
        assert sorted(r["verified"] for r in row["after"]["routes"]) == [False, True]
    denied = run(capsys, args + ["--forbid-provider", "platform/base"], 1)
    assert len(denied["policy"]["findings"]) == 2


def test_new_path_and_budget_do_not_mask_a_finding(tmp_path, capsys):
    before = collection(tmp_path / "before")
    path, bundles = collection(tmp_path / "after")
    root = path.parent
    base = (root / "base.tar").read_bytes()
    publish(
        root,
        "pair",
        "sdk",
        pack([("old", base), ("second", base)]),
        inputs=[declaration("platform/base", "base", base)],
        files=[("dep", root / "base.tar")],
    )
    bundles[1] = ("sdk", root / "pair")
    save(path, release_scope.make_scope(bundles))
    args = arguments(before, (path, bundles)) + ["--fail-on-new"]
    result = run(capsys, args, 1)
    assert result["changes"][1]["changes"] == ["new-file"]
    partial = run(capsys, args + ["--max-paths", "1", "--forbid-provider", "platform/base"], 2)
    assert not partial["coverage"]["complete"]
    assert partial["policy"]["findings"][0]["policy"] == "forbidden-provider"


def assembled_pair(root, *, target="/x", replacement=False):
    from .test_assembly import freeze, step

    root.mkdir()
    data = pack([("a", b"one"), ("b", b"two")])
    publish(root, "base", "base", data)
    publish(root, "other", "other", data)
    files = [("y", b"two")]
    steps = [step("sdk", "/b", b"two", "/y")]
    if target:
        files.append((target[1:], b"one"))
        steps.append(step("sdk", "/a", b"one", target))
        if replacement:
            steps.append(step("sdk", "/a", b"one", target))
            steps[-1]["sources"][0]["input"] = "sdk:second"
    publish(
        root,
        "sdk",
        "sdk",
        pack(files),
        inputs=[declaration("base", "base", data), dict(declaration("other", "other", data), id="second")],
        files=[("dep", root / "base.tar"), ("second", root / "other.tar")],
    )
    return freeze(root, ["base", "other", "sdk"], steps)


def assembled_args(old, new):
    return arguments(old[:2], new[:2]) + [
        "--before-assembly",
        str(old[2]),
        "--after-assembly",
        str(new[2]),
        "--source-path",
        "/a",
    ]


def test_partial_plan_cannot_clear_provider_or_invent_inclusion(tmp_path, capsys):
    old = assembled_pair(tmp_path / "full")
    plan = json.loads(old[2].read_text())
    plan["steps"].pop()
    partial = (*old[:2], save(tmp_path / "partial.json", plan))
    deny = ["--forbid-provider", "base"]
    run(capsys, assembled_args(old, old) + deny, 1)
    for side, args in (("after", assembled_args(old, partial)), ("before", assembled_args(partial, old))):
        for policy in ([], ["--require-complete"], ["--fail-on-new"], deny):
            report = run(capsys, args + policy, 2 if policy else 0)
            assert report["coverage"] == {
                "complete": False,
                "gaps": [{"reason": "unmapped-destination", "record": "sdk:img", "path": "/x", "side": side}],
            }
            assert report["changes"][0]["changes"] == ["missing-evidence"]
            assert not any(f["policy"] == "new-inclusion" for f in report["policy"]["findings"])
    assert sbom_cli.main(assembled_args(old, partial) + deny) == 2
    text = capsys.readouterr().out
    assert "unmapped-destination" in text and "after" in text and "/x" in text


def test_assembly_proven_removal_move_and_replacement(tmp_path, capsys):
    old = assembled_pair(tmp_path / "old")
    for name, change, options in (
        ("gone", "removed", {"target": None}),
        ("moved", "relocated", {"target": "/z"}),
        ("replaced", "removed", {"replacement": True}),
    ):
        new = assembled_pair(tmp_path / name, **options)
        report = run(capsys, assembled_args(old, new) + ["--require-complete", "--fail-on-new"])
        assert report["coverage"]["complete"]
        assert report["changes"][0]["changes"] == [change]


def test_unexplained_old_copy_is_not_a_move(tmp_path, capsys):
    # The two writes have the same bytes. Both destinations still exist.
    from .test_assembly import freeze, step

    data = pack([("a", b"one")])
    publish(tmp_path, "base", "base", data)
    publish(
        tmp_path,
        "sdk",
        "sdk",
        pack([("x", b"one"), ("z", b"one")]),
        inputs=[declaration("base", "base", data)],
        files=[("dep", tmp_path / "base.tar")],
    )
    old = freeze(tmp_path, ["base", "sdk"], [step("sdk", "/a", b"one", "/x")])
    plan = json.loads(old[2].read_text())
    plan["steps"][0]["destination"]["path"] = "/z"
    new = (*old[:2], save(tmp_path / "new.json", plan))
    result = run(capsys, assembled_args(old, new) + ["--require-complete"], 2)
    assert result["changes"][0]["changes"] == ["missing-evidence"]
    assert {(gap["side"], gap["path"]) for gap in result["coverage"]["gaps"]} == {("before", "/z"), ("after", "/x")}


def test_headless_comparison_uses_independent_limits_and_same_policies(tmp_path, capsys):
    from bst_tree.api import ReleaseInputs, compare_releases

    side = collection(tmp_path / "side")
    inputs = ReleaseInputs(*side)
    cli = run(capsys, arguments(side, side) + ["--forbid-provider", "platform/base", "--max-entries", "5"], 1)
    report = compare_releases(inputs, inputs, output="base:img", forbidden=["platform/base"], max_entries=5)
    assert report == cli and report["before"] == report["after"]
    assert compare_releases(inputs, inputs, from_release="base")["policy"]["status"] == 0
    for changes in (
        {"element": "app.bst"},
        {"max_depth": 65},
        {"max_paths": 1001},
        {"max_entries": False},
        {"timeout": float("nan")},
        {"require_complete": 1},
        {"forbidden": "platform/base"},
        {"relation": "assembled"},
    ):
        with pytest.raises(ValueError):
            compare_releases(inputs, inputs, output="base:img", **changes)
    with pytest.raises(ValueError, match="both"):
        compare_releases(inputs, ReleaseInputs(*side, assembly="absent"), output="base:img")

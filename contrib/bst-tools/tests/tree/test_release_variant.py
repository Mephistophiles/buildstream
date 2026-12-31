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
"""Private cache evidence stays separate from public release routes."""

import hashlib
import json
import sys

import pytest
from core.release_workflow import inventory, variant_exercise

from bst_tools.cas import observation
from bst_tools.cas.turnover import turnover
from bst_tools.tree import release_scope, sbom_cli
from bst_tools.tree.review import main
from bst_tools.tree.review_releases import ReleaseApp

from .test_cache_pressure import capture as observe
from .test_contracts import check
from .test_release import save
from .test_release_scope import pack, publish
from .test_review import detail


@pytest.mark.parametrize("sealed", [False, True])
async def test_variant_review(tmp_path, monkeypatch, capsys, sealed):
    if sealed:
        before, capture = tmp_path / "old.jsonl", tmp_path / "worker.jsonl"
        observe(before, 1, [("private/base", "a" * 64, "ab")])
        observe(capture, 2, [("private/base", "a" * 64, "ba")])
        history = turnover([before, capture], sort="changed")
        delta = history["rows"][0]["deltas"][0]
        assert delta["changed_key_examples"] == ["a" * 64]
        assert delta["retained_bytes"] == 20 and delta["new_bytes"] == delta["lost_bytes"] == 0
        tree = {"sha256": hashlib.sha256(b"ba").hexdigest(), "size": 12}
    else:
        tree = {"sha256": "c" * 64, "size": 73}
        capture = inventory(tmp_path, "c" * 64 + "/73")
    args, report = variant_exercise(tmp_path, capture, tree)
    check("bst-sbom", report)
    if sealed:
        identity = {"id": history["observations"][-1]["id"], "sequence": 2, "scope": "files"}
        for side in ("before", "after"):
            assert report[side]["cas_variant"]["observation"] == identity
        assert "/cache/" not in json.dumps(report)
    assert sbom_cli.main(args) == 2
    assert "base:repack   key same   files matched" in capsys.readouterr().out
    apps = []
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(ReleaseApp, "run", lambda app: apps.append(app))
    assert main(args) == 0
    (app,) = apps
    assert app.report == report
    async with app.run_test(size=(140, 38)) as pilot:
        await pilot.press("g")
        assert "base:twin   key different   files matched" in detail(app)
        assert "unmapped-destination" in detail(app)
        if sealed:
            assert "Observation #2" in detail(app)


def test_partial_and_conflicting_bindings(tmp_path, capsys):
    archive = pack([("binary", b"package")])
    tree = {"sha256": "c" * 64, "size": 73}
    bundles = []
    for name, declaration in (
        ("missing", None),
        ("exact", tree),
        ("size", dict(tree, size=74)),
        ("hash", dict(tree, sha256="d" * 64)),
        ("foreign", tree),
    ):
        publish(tmp_path, name, "other" if name == "foreign" else "platform", archive, cas_tree=declaration)
        bundles.append((name, tmp_path / name))
    scope = save(tmp_path / "scope.json", release_scope.make_scope(bundles))
    bindings = [value for name, path in bundles for value in ("--bundle", name, str(path))]
    capture = inventory(tmp_path, "c" * 64 + "/73", "d" * 64 + "/73", None)
    args = [
        "--json",
        "--release-scope",
        str(scope),
        *bindings,
        "--cas-variant",
        str(capture),
        "private/base",
        "a" * 64,
        "platform",
        "app.bst",
    ]

    def search():
        assert sbom_cli.main([*args, "--index", str(tmp_path / "reuse.db")]) == 0
        result = json.loads(capsys.readouterr().out)
        check("bst-sbom", result)
        return result

    report = search()
    assert set(report["starts"]) == {"exact:img", "hash:img"}
    assert report["cas_variant"]["ambiguous"] and report["cas_variant"]["files_roots"] == 2
    assert not report["matches"] and report["result"] == "unknown"
    assert {row["reason"] for row in report["coverage"]["gaps"]} == {
        "ambiguous-cas-files",
        "missing-cas-files",
        "missing-cas-declaration",
        "conflicting-cas-tree",
    }
    inventory(tmp_path, "c" * 64 + "/73")
    assert search()["starts"] == ["exact:img"]
    args[-3] = "e" * 64
    report = search()
    assert report["starts"] == [] and report["coverage"]["gaps"][0]["reason"] == "missing-cas-key"
    args[-3] = "a" * 64
    args[-1] = "junction.bst:app.bst"
    assert search()["coverage"]["gaps"][0]["reason"] == "missing-cas-element"
    for invalid in ("app", "/path.bst", "../app.bst"):
        assert sbom_cli.main([*args[:-1], invalid]) == 2
        capsys.readouterr()
    args[-3] = "abcd"
    assert sbom_cli.main(args) == 2
    capsys.readouterr()
    args[-3] = "a" * 64
    capture.write_bytes(capture.read_bytes() + b"{}\n")
    assert sbom_cli.main(args) == 2
    assert "trailing" in capsys.readouterr().err


def sealed_capture(path, *, scope="all", damage=None):
    roots = ["c" * 64 + "/73", "d" * 64 + "/73"]
    rows = [
        {
            **observation.HEADER,
            "scope": scope,
            "cas_directory": "/private-worker/cas",
            "refs_directory": "/private-worker/refs",
            "sequence": 19,
            "worker": "private-worker",
            "started_ns": 10,
            "finished_ns": 11,
        },
        *({"type": "tree", "root": root} for root in roots),
        *(
            {
                "type": "ref",
                "element": "private/base",
                "alias": f"private-alias-{i}",
                "strong_key": "a" * 64,
                "files": root if scope != "buildtree" else None,
                "buildtree": root if scope != "files" else None,
            }
            for i, root in enumerate(roots)
        ),
    ]
    if damage == "scope":
        rows[0]["scope"] = "files"
    if damage == "tree":
        rows[-1]["files"] = "e" * 64 + "/73"
    if damage == "duplicate":
        rows[-1]["alias"] = rows[-2]["alias"]
    if damage == "orphan":
        rows[-1].update(files=roots[0], buildtree=None)
    body = b"".join(observation._line(row) for row in rows)
    footer = {
        "type": "end",
        "refs": 2,
        "trees": 2,
        "members": 0,
        "complete": True,
        "unique_bytes": int(damage == "total"),
        "id": hashlib.sha256(body).hexdigest(),
    }
    if damage == "id":
        footer["id"] = "0" * 64
    path.write_bytes(body + observation._line(footer) + (b"{}\n" if damage == "trailing" else b""))


@pytest.mark.parametrize("damage", ["id", "trailing", "scope", "tree", "duplicate", "orphan", "total"])
def test_observation_validated_before_release_index(tmp_path, capsys, damage):
    path = tmp_path / "export.jsonl"
    sealed_capture(path, damage=damage)
    index = tmp_path / "unused.db"
    args = [
        "--release-scope",
        str(tmp_path / "unopened.json"),
        "--index",
        str(index),
        "--cas-variant",
        str(path),
        "private/base",
        "a" * 64,
        "platform",
        "app.bst",
        "--json",
    ]
    assert sbom_cli.main(args) == 2
    output = capsys.readouterr()
    assert not output.out and "unopened.json" not in output.err and not index.exists()
    assert "observation" in output.err.lower() or "scope" in output.err.lower()


def test_observation_multiple_roots_and_buildtree_only(tmp_path, capsys):
    archive = pack([("binary", b"package")])
    bundles = []
    for name, digest in (("one", "c"), ("two", "d"), ("missing", None)):
        tree = {"sha256": digest * 64, "size": 73} if digest else None
        publish(tmp_path, name, "platform", archive, cas_tree=tree)
        bundles.append((name, tmp_path / name))
    scope = save(tmp_path / "scope.json", release_scope.make_scope(bundles))
    bindings = [value for name, path in bundles for value in ("--bundle", name, str(path))]
    path = tmp_path / "private-worker.jsonl"
    args = [
        "--release-scope",
        str(scope),
        *bindings,
        "--cas-variant",
        str(path),
        "private/base",
        "a" * 64,
        "platform",
        "app.bst",
        "--index",
        str(tmp_path / "reuse.db"),
        "--json",
    ]

    def search(kind):
        sealed_capture(path, scope=kind)
        assert sbom_cli.main(args) == 0
        raw = capsys.readouterr().out
        assert all(private not in raw for private in ("private-alias", "private-worker", "private/base"))
        report = json.loads(raw)
        check("bst-sbom", report)
        return report, {gap["reason"] for gap in report["coverage"]["gaps"]}

    report, gaps = search("all")
    assert report["cas_variant"]["ambiguous"] and set(report["starts"]) == {"one:img", "two:img"}
    assert gaps == {"ambiguous-cas-files", "missing-cas-declaration"}
    assert not report["matches"]
    report, gaps = search("buildtree")
    assert "missing-cas-files" in gaps and not report["starts"] and not report["matches"]

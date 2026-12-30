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

import json
import sys

from core.release_workflow import inventory, variant_exercise

from bst_tools.tree import release_scope, sbom_cli
from bst_tools.tree.review import main
from bst_tools.tree.review_releases import ReleaseApp

from .test_contracts import check
from .test_release import save
from .test_release_scope import pack, publish
from .test_review import detail


async def test_variant_review(tmp_path, monkeypatch, capsys):
    tree = {"sha256": "c" * 64, "size": 73}
    capture = inventory(tmp_path, "c" * 64 + "/73")
    args, report = variant_exercise(tmp_path, capture, tree)
    check("bst-sbom", report)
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

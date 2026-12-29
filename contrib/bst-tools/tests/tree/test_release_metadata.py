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
"""Declared tools and snapshots are independent of file and import evidence."""

import hashlib
import json

import pytest
from core.release_workflow import publish as publish_chain
from jsonschema import ValidationError

from bst_tools.tree import release_scope, release_search, sbom_cli
from bst_tree.api import ReleaseInputs, compare_releases

from .test_contracts import check
from .test_release import save
from .test_release_compare import arguments, collection, run
from .test_release_scope import publish

OLD = {"name": "clang", "version": "17.0.6"}
NEW = {"name": "clang", "version": "22.1.3"}
LLD = {"name": "lld", "version": "22.1.3"}
SNAPSHOT = {"sha256": "a" * 64, "size": 20}


def test_compiler_only_change_and_warm_replay(tmp_path, capsys):
    old = collection(tmp_path / "old", metadata={"tools": [OLD]})
    new = collection(tmp_path / "new", metadata={"tools": [NEW]})
    args = arguments(old, new) + ["--fail-on-new", "--require-complete"]
    result = run(capsys, args)
    (row,) = result["changes"]
    assert row["changes"] == ["unchanged"]
    assert row["before"] == row["after"]
    assert row["before"]["routes"][0]["verified"]
    assert result["coverage"]["complete"] and not result["policy"]["findings"]
    (diff,) = result["build_metadata"]["changes"]
    assert diff["before"] == diff["after"] == "base:job-img"
    assert diff["routes"] == [
        {
            "change": 0,
            "output": "base:img",
            "role": "producer",
            "before": [0],
            "after": [0],
        }
    ]
    assert diff["tools"] == [
        {
            "name": "clang",
            "before": ["17.0.6"],
            "after": ["22.1.3"],
            "status": "changed",
        }
    ]
    index = tmp_path / "index.db"
    before, after = ReleaseInputs(*old), ReleaseInputs(*new)
    options = {"output": "base:img", "fail_on_new": True, "require_complete": True}
    assert compare_releases(before, after, **options) == result
    assert compare_releases(before, after, index=index, **options) == result
    assert sbom_cli.main([*args, "--index", str(index), "--index-stats", "--json"]) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out) == result
    assert json.loads(captured.err)["imported"] == 0
    assert sbom_cli.main(args) == 0
    output = capsys.readouterr().out
    assert "base:job-img" in output and "17.0.6 -> 22.1.3" in output
    for report in (result, result["before"]):
        report["build_metadata"]["format_version"] = 2
        with pytest.raises(ValidationError):
            check("bst-sbom", report)
        report["build_metadata"]["format_version"] = 1


@pytest.mark.parametrize(
    "old,new,expected",
    [
        ([LLD, OLD, OLD], [OLD, LLD], None),
        ([OLD], [], "removed"),
        ([], [NEW], "added"),
        ([OLD], None, "unknown"),
        (None, [NEW], "unknown"),
        (None, [], "empty"),
        ([NEW, OLD, NEW], [OLD], "conflict"),
        ([NEW, OLD], [OLD, NEW], "conflict"),
    ],
)
def test_tools(tmp_path, capsys, old, new, expected):
    def side(name, tools):
        return collection(tmp_path / name, metadata={} if tools is None else {"tools": tools})

    result = run(capsys, arguments(side("a", old), side("b", new)))
    diffs = result["build_metadata"]["changes"]
    data = result["before"]["build_metadata"]["builds"].get("base:job-img", {})
    if expected is None:
        assert data["tools"] == [OLD, LLD] and not diffs
        return
    (diff,) = diffs
    if old is None or new is None:
        assert diff["missing_tools"] == ("before" if old is None else "after")
    if expected == "empty":
        assert "tools" not in diff
        return
    (tool,) = diff["tools"]
    assert tool["status"] == expected
    for key, tools in (("before", old), ("after", new)):
        assert tool[key] == (None if tools is None else sorted({t["version"] for t in tools}))
    if expected == "conflict":
        assert data == {"tools": [OLD, NEW], "conflicts": ["clang"]}
        assert "clang 17.0.6 (conflict)" in release_search.render(result["before"])


@pytest.mark.parametrize("new", [dict(SNAPSHOT, size=21), dict(SNAPSHOT, sha256="b" * 64), None])
def test_snapshot_only(tmp_path, capsys, new):
    before = collection(tmp_path / "a", metadata={"snapshot": SNAPSHOT})
    after = collection(tmp_path / "b", metadata={"snapshot": new} if new else {})
    result = run(capsys, arguments(before, after))
    (diff,) = result["build_metadata"]["changes"]
    assert "tools" not in diff and "missing_tools" not in diff
    assert diff["snapshot"] == {
        "before": SNAPSHOT,
        "after": new,
        "status": "changed" if new else "unknown",
    }
    assert result["changes"][0]["changes"] == ["unchanged"]
    assert "a" * 64 + " (20 bytes)" in release_search.render(result["before"])


def test_same_bytes_are_not_a_build_pair(tmp_path, capsys):
    def side(name, tool):
        root = tmp_path / name
        scope, bundles = collection(root)
        publish(
            root,
            "mirror",
            "other",
            (root / "base.tar").read_bytes(),
            metadata={"tools": [tool]},
        )
        bundles.append(("mirror", root / "mirror"))
        return save(scope, release_scope.make_scope(bundles)), bundles

    before, after = side("old", OLD), side("new", NEW)
    result = run(capsys, arguments(before, after))
    assert not result["build_metadata"]["changes"]
    assert "mirror:job-img" not in release_search.render(result["before"])

    # A digest selects both candidate producers. Only the base input was verified.
    digest = hashlib.sha256((tmp_path / "old" / "base.tar").read_bytes()).hexdigest()
    report = compare_releases(ReleaseInputs(*before), ReleaseInputs(*after), digest=digest)
    check("bst-sbom", report)
    (diff,) = report["build_metadata"]["changes"]
    (ref,) = diff["routes"]
    assert ref["output"] == "mirror:img"
    for side in ("before", "after"):
        routes = report["changes"][ref["change"]][side]["routes"]
        assert len(routes) == 2 and sum(route["verified"] for route in routes) == 1
        (index,) = ref[side]
        assert not routes[index]["verified"]


def test_replaced_provider_is_not_a_toolchain_change(tmp_path, capsys):
    a = collection(tmp_path / "a", metadata={"tools": [OLD]})
    b = collection(tmp_path / "b", repo="new/owner", metadata={"tools": [NEW]})
    assert not run(capsys, arguments(a, b))["build_metadata"]["changes"]


def test_nested_and_assembled_routes(tmp_path):
    def chain(name, metadata):
        root = tmp_path / name
        root.mkdir()
        bundles, steps = publish_chain(root, metadata)
        scope = save(root / "scope.json", release_scope.make_scope(bundles))
        plan = save(
            root / "plan.json",
            {
                "format_version": 1,
                "scope_sha256": hashlib.sha256(scope.read_bytes()).hexdigest(),
                "steps": steps,
            },
        )
        return ReleaseInputs(scope, bundles), ReleaseInputs(scope, bundles, assembly=plan)

    old = chain("a", {})
    new = chain(
        "b",
        {
            "base": {"tools": [NEW]},
            "sdk": {"snapshot": SNAPSHOT},
            "product": {"tools": [LLD]},
        },
    )
    legacy = compare_releases(old[0], old[0], output="base:img")
    assert "build_metadata" not in legacy and "build_metadata" not in legacy["before"]
    check("bst-sbom", legacy)
    for i, options in enumerate(({}, {"source_path": "/usr/share/codec.dat"})):
        result = compare_releases(old[i], new[i], output="base:img", require_complete=True, **options)
        check("bst-sbom", result)
        assert result["policy"]["status"] == 0
        assert all(row["changes"] == ["unchanged"] for row in result["changes"])
        participants = set()
        for diff in result["build_metadata"]["changes"]:
            for ref in diff["routes"]:
                row = result["changes"][ref["change"]]
                participants.add((diff["after"], ref["role"], row["output"]))
                for side in ("before", "after"):
                    assert ref[side] == [0] and row[side]["routes"][0]["verified"]
        assert participants == {
            ("base:job", "producer", "sdk:img"),
            ("base:job", "producer", "product:img"),
            ("sdk:job", "consumer", "sdk:img"),
            ("sdk:job", "intermediate", "product:img"),
            ("product:job", "consumer", "product:img"),
        }

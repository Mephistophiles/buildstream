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
import copy
import io
import json
import random

import pytest
from .test_semantic import graph

from bst_tools.tree.impact import compare_impact, consumers, has_impact, removal_impact, simulate
from bst_tools.tree.impact_cli import main
from bst_tools.tree.model import DETAIL_FIELDS, write_snapshot
from bst_tools.tree.semantic import SemanticDiff


def example():
    return graph(
        {
            ("image", "sdk"): ["build"],
            ("sdk", "clang"): ["build"],
            ("sdk", "lib"): ["run"],
            ("image", "debug"): ["build", "run"],
            ("debug", "gdb"): ["run"],
            ("debug", "lib"): ["run"],
            ("gdb", "binutils"): ["run"],
            ("binutils", "zlib"): ["run"],
            ("image", "app"): ["run"],
            ("app", "zlib"): ["run"],
            ("unrelated", "lib"): ["run"],
        },
        targets=("image", "sdk"),
    )


def views(report, target="image"):
    return next(t["scopes"] for t in report["targets"] if t["target"] == target)


def test_consumers_keep_paths_per_root_and_exclude_other_subgraphs():
    g = example()
    result = consumers(g, "lib")
    assert result["affected_targets"] == ["image", "sdk"]
    assert views(result)["build"] == {
        "path": ["image", "debug", "lib"],
        "direct": ["debug", "sdk"],
        "transitive": ["image"],
    }
    assert views(result)["run"]["direct"] == ["debug"]
    assert views(result, "sdk")["build"]["path"] is None
    assert views(result, "sdk")["run"]["direct"] == ["sdk"]
    assert "unrelated" not in views(result)["all"]["direct"]
    assert consumers(g, "clang", scope="build")["affected_targets"] == ["sdk"]
    assert views(consumers(g, "clang"))["all"]["path"] == ["image", "sdk", "clang"]
    assert not has_impact(consumers(g, "clang", scope="run"))
    g.edges["image", "lib"] = frozenset(["run"])
    assert views(consumers(g, "lib"))["run"]["transitive"] == []


def test_node_removal_preserves_other_routes_details_and_original_graph():
    g = example()
    g.details = {n: {field: {} for field in DETAIL_FIELDS} for n in g.nodes}
    g.provenance = {n: {"element": n} for n in g.nodes}
    before = copy.deepcopy(g.as_dict())
    edited = simulate(g, remove=["debug"])
    assert "debug" not in edited.nodes and "gdb" in edited.nodes
    assert set(edited.details) == set(edited.provenance) == set(edited.nodes)
    assert all("debug" not in edge for edge in edited.edges)
    report = removal_impact(g, remove=["debug"])
    assert has_impact(report) and report["cache_checked"] is False
    assert all(row["observed_keys"] is None for row in report["targets"])
    image = views(report)
    assert image["run"]["removed"] == ["binutils", "debug", "gdb", "lib"]
    assert image["run"]["retained"] == [{"name": "zlib", "path": ["image", "app", "zlib"]}]
    assert image["build"]["removed"] == ["binutils", "debug", "gdb", "zlib"]
    assert image["build"]["retained"] == [{"name": "lib", "path": ["image", "sdk", "lib"]}]
    assert image["all"]["removed"] == ["binutils", "debug", "gdb"]
    assert not views(report, "sdk")["all"]["removed"]
    assert g.as_dict() == before


def test_single_role_batch_and_nested_target():
    g = example()
    delta = removal_impact(g, remove_roles=[("image", "debug", "run")])
    assert not views(delta)["all"]["removed"] and not views(delta)["all"]["retained"]
    assert views(delta)["run"]["removed"] == ["binutils", "debug", "gdb", "lib"]
    assert not views(delta)["build"]["removed"]
    assert has_impact(delta)
    both = removal_impact(g, remove_edges=[("image", "debug")], remove=["app"])
    assert "zlib" in views(both)["all"]["removed"]
    assert views(both)["run"]["retained"] == []
    r = removal_impact(g, targets=["debug"], remove_edges=[("gdb", "binutils")], scope="run")
    assert views(r, "debug")["run"]["removed"] == ["binutils", "zlib"]
    assert set(views(r, "debug")) == {"run"}
    assert g.edges["image", "debug"] == {"build", "run"}


def test_longer_route_cut_with_unchanged_shortest_path_and_cycle():
    g = example()
    g.edges["zlib", "app"] = frozenset(["run"])
    g.edges["image", "binutils"] = frozenset(["run"])
    report = removal_impact(g, remove_edges=[("gdb", "binutils")], scope="run")
    assert not has_impact(report)
    assert views(report)["run"]["retained"] == [
        {"name": "app", "path": ["image", "app"]},
        {"name": "binutils", "path": ["image", "binutils"]},
        {"name": "zlib", "path": ["image", "app", "zlib"]},
    ]


def test_simulation_agrees_with_closure_diff_on_cyclic_graphs():
    rng = random.Random(37)
    names = list("abcdef")
    for _ in range(50):
        edges = {
            (a, b): rng.choice([["build"], ["run"], ["build", "run"]])
            for a in names
            for b in names
            if rng.random() < 0.28
        }
        g = graph(edges, targets=("a", "b"), extra=names)
        edge = rng.choice(sorted(edges))
        removed = rng.choice(names[2:])
        edited = simulate(g, remove=[removed], remove_edges=[edge])
        result = removal_impact(g, remove=[removed], remove_edges=[edge])
        model = SemanticDiff(g, edited)
        for root in g.targets:
            for role in ("build", "run"):
                view = views(result, root)[role]
                expected = model.changes(root, role)
                assert view["removed"] == sorted(r["name"] for r in expected if r["change"] == "removed")
                assert view["retained"] == [
                    {"name": r["name"], "path": model.path(1, root, r["name"], role)}
                    for r in expected
                    if r["change"] == "retained"
                ]


def test_compare_reports_only_observed_keys_and_distinct_target_coverage():
    old, new = example(), example()
    new.nodes["image"]["key"] = "b"
    new.nodes["lib"]["key"] = None
    new.nodes["clang"]["key"] = "c"
    report = compare_impact(old, new, scope="run", targets=["image"])
    assert has_impact(report)
    assert report["targets"][0]["observed_keys"] == {
        "changed": [{"name": "image", "old": "a", "new": "b"}],
        "unknown": ["lib"],
    }
    new.targets = ["app"]
    report = compare_impact(old, new)
    assert report["targets"] == [] and report["targets_added"] == ["app"]
    assert report["targets_removed"] == ["image", "sdk"]


def test_snapshot_cli_and_check(tmp_path, capsys, monkeypatch):
    g = example()
    path = tmp_path / "before.json"
    write_snapshot(g, path)
    original = path.read_bytes()
    base = ["--snapshot", str(path), "--check"]
    assert main(["clang", *base, "--scope", "build", "--target", "image"]) == 0
    assert "unreachable" in capsys.readouterr().out
    assert main(["clang", *base, "--format", "json"]) == 1
    assert json.loads(capsys.readouterr().out) == consumers(g, "clang")
    assert main(["image", *base, "--remove", "gdb", "--scope", "run"]) == 1
    output = capsys.readouterr().out
    assert "Still reachable" in output and "image -> app -> zlib" in output
    assert "--" not in output and "@build" not in output
    assert main([*base, "--remove-edge", "sdk", "clang", "--scope", "run"]) == 0
    capsys.readouterr()
    monkeypatch.setattr("sys.stdin", io.StringIO(original.decode()))
    assert main(["--snapshot", "-", "--remove-role", "image", "debug", "run", "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["removals"]["edges"] == [
        {"from": "image", "to": "debug", "roles": ["run"]}
    ]
    assert path.read_bytes() == original
    other = tmp_path / "after.json"
    write_snapshot(simulate(g, remove=["gdb"]), other)
    for args in ([], ["--compare"]):
        assert main([*args, str(path), str(other), "--target", "image", "--check"]) == 1
        assert "Observed keys" in capsys.readouterr().out


@pytest.mark.parametrize(
    "args",
    [
        ["--remove", "image"],
        ["--remove", "absent"],
        ["--remove-edge", "sdk", "image"],
        ["--remove-role", "image", "sdk", "run"],
        ["--remove-role", "image", "debug", "unknown"],
        ["--target", "absent", "lib"],
        ["absent"],
        ["-C", "foo", "lib"],
        ["-o", "arch", "x", "lib"],
        [],
    ],
)
def test_bad_requests_are_errors_without_partial_output(tmp_path, capsys, args):
    path = tmp_path / "g.json"
    write_snapshot(example(), path)
    assert main(["--snapshot", str(path), *args]) == 2
    output = capsys.readouterr()
    assert output.err and not output.out


def test_live_options_and_ambiguous_requests(monkeypatch, capsys):
    calls = []

    def capture(targets, directory, options, **kwargs):
        calls.append((targets, directory, options))
        return example()

    monkeypatch.setattr("bst_tools.tree.impact_cli.capture", capture)
    assert main(["-o", "arch", "arm64", "image", "-C", "project", "--remove", "debug"]) == 0
    assert calls == [(["image"], "project", [["arch", "arm64"]])]
    assert main(["--compare", "-", "-"]) == 2
    assert main(["--compare", "a", "b", "--remove", "debug"]) == 2
    assert main(["clang"]) == 2
    assert len(calls) == 1

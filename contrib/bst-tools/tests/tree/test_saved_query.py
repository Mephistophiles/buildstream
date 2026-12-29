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
"""Regression tests for saved queries and root-relative graph analysis."""

import json
import random
from collections import deque
from dataclasses import replace

import pytest

from bst_tools.tree.headless import query_main
from bst_tree import api


def graph(version=1):
    nodes = {name: {"kind": "manual", "key": None, "source_info": None, "workspace": False} for name in "ABC"}
    edges = {("A", "B"): frozenset(["build"]), ("B", "C"): frozenset(["build"])}
    details = {n: {"config": {}, "vars": {}, "env": {}, "public": {}} for n in nodes} if version >= 2 else None
    provenance = None
    if version == 3:
        entries = [
            {"path": "/" + name, "value": {}, "value_available": True, "raw": {}, "origin": {}, "references": []}
            for name in details["A"]
        ]
        provenance = {n: {"element": n, "history_available": False, "entries": entries} for n in nodes}
    return api.Graph(["A", "B"], nodes, edges, {"project": "private"}, details, provenance)


@pytest.mark.parametrize("storage", ["json", "gzip", "packed"])
@pytest.mark.parametrize("version", [1, 2, 3])
def test_replay_shared_build_roots(tmp_path, storage, version):
    snapshot, query = tmp_path / "snapshot", tmp_path / "query.json"
    g = graph(version)
    api.write_snapshot(g, snapshot, storage=storage)
    original = snapshot.read_bytes()
    for scope in ("run", "build"):
        with pytest.raises(ValueError, match="scoped"):
            api.write_snapshot(g.scoped(scope), snapshot, storage=storage)
        assert snapshot.read_bytes() == original
    report = api.query_graph(g, "paths", element="C", scope="build")
    api.write_query(report, query)
    assert json.loads(query.read_text()) == {
        "kind": "graph-query",
        "format_version": 1,
        "query": "paths",
        "element": "C",
        "scope": "build",
        "requested_targets": ["A", "B"],
    }
    loaded = api.read_snapshot(snapshot)
    assert loaded == g
    assert loaded.paths_to("C") == [["A", "B", "C"], ["B", "C"]]
    replay = api.replay_query(loaded, query)
    assert replay == report
    assert [p["nodes"] for p in replay["paths"]] == [["B", "C"]]
    # Select the saved roots on another snapshot and recompute the answer.
    other = replace(loaded, targets=["C"], edges={**g.edges, ("B", "C"): frozenset(["run"])})
    assert [p["nodes"] for p in api.replay_query(other, query)["paths"]] == [["A", "B", "C"]]
    assert other.targets == ["C"]


@pytest.mark.parametrize(
    "command,args,status",
    [
        ("tree", ["--match", "C"], 0),
        ("rdeps", ["C", "--direct"], 0),
        ("paths", ["C"], 0),
        ("path", ["A", "C"], 1),
        ("chains", ["B", "C", "--max-chains", "2"], 0),
        ("rebuild", ["B", "C"], 0),
    ],
)
def test_save_and_replay_cli(tmp_path, capsys, command, args, status):
    snapshot, query = tmp_path / "graph.bstsnap", tmp_path / "query.json"
    api.write_snapshot(graph(3), snapshot)
    common = ["--snapshot", str(snapshot), "--format", "json"]
    assert query_main(command, [*args, "--scope", "build", "--save-query", str(query), *common]) == status
    result = capsys.readouterr()
    assert "private" not in query.read_text()
    if command == "tree":
        assert json.loads(result.out)["roots"] == ["B"]
        assert json.loads(query.read_text())["requested_targets"] == ["A", "B"]
    assert query_main(command, [*common, "--replay-query", str(query)]) == status
    assert capsys.readouterr() == result


def test_live_query_replays_offline_with_cycles_and_chain_limit(tmp_path, monkeypatch, capsys):
    g = graph()
    g.edges["A", "C"] = frozenset(["build"])
    g.edges["B", "C"] = frozenset(["build", "run"])
    g.edges["B", "A"] = frozenset(["run"])
    snapshot, query = tmp_path / "graph.json", tmp_path / "chains.json"
    api.write_snapshot(g, snapshot)
    calls = []

    def capture(targets, directory, options, *, run):
        calls.append(targets)
        return g

    monkeypatch.setattr("bst_tools.tree.headless.capture", capture)
    args = ["A", "C", "--scope", "build", "--max-chains", "1", "--save-query", str(query), "--json"]
    assert query_main("chains", args) == 3
    first = capsys.readouterr()
    assert json.loads(first.out)["paths"][0]["nodes"] == ["A", "B", "C"]
    assert query_main("chains", ["--replay-query", str(query), "--snapshot", str(snapshot), "--json"]) == 3
    assert capsys.readouterr() == first
    assert calls == [["A", "C"]]


def test_cli_conflicting_inputs(tmp_path, capsys):
    snapshot, query = str(tmp_path / "graph.json"), str(tmp_path / "query.json")
    g = graph()
    api.write_snapshot(g, snapshot)
    api.write_query(api.query_graph(g, "paths", element="C"), query)
    replay = ["--replay-query", query]
    offline = ["--snapshot", snapshot]
    assert query_main("paths", replay) == 2
    assert query_main("paths", [*offline, "C", "--save-query", snapshot]) == 2
    assert api.read_snapshot(snapshot) == g
    assert query_main("paths", offline) == 2
    assert query_main("path", [*offline, "A"]) == 2
    assert query_main("tree", offline + replay) == 2
    for extra in (["C"], ["--scope", "all"], ["-C", "."], ["C", "A"]):
        assert query_main("paths", offline + replay + extra) == 2
    assert not capsys.readouterr().out


def test_invalid_query(tmp_path):
    g, query = graph(), tmp_path / "query.json"
    api.write_query(api.query_graph(g, "chains", source="B", element="C"), query)
    data = json.loads(query.read_text())
    with pytest.raises(ValueError, match="unscoped"):
        api.query_graph(g.scoped("build"), "paths", element="C")
    with pytest.raises(ValueError, match="unscoped"):
        api.replay_query(g.scoped("build"), query)
    with pytest.raises(ValueError, match="absent"):
        api.replay_query(replace(g, nodes={"C": g.nodes["C"]}, targets=["C"], edges={}), query)
    for change in [
        {"format_version": True},
        {"format_version": 2},
        {"kind": "tree"},
        {"query": []},
        {"scope": "any"},
        {"requested_targets": ["A"]},
        {"requested_targets": ["B", "B"]},
        {"element": "missing"},
        {"max_chains": True},
        {"max_chains": 0},
        {"direct": False},
        {"snapshot": "unsafe.json"},
        {"graph": g.as_dict()},
    ]:
        query.write_text(json.dumps({**data, **change}))
        with pytest.raises(ValueError):
            api.replay_query(g, query)
    query.write_text('{"kind":"graph-query","kind":"graph-query"}')
    with pytest.raises(ValueError, match="Duplicate"):
        api.replay_query(g, query)


def reference(graph, root, role):
    """Enumerate legal first edges, then propagate ancestors along runtime edges."""
    paths = {root: [root]}
    direct = {name: set() for name in graph.nodes}
    ancestors = {name: set() for name in graph.nodes}
    pending = deque([([root], role, {root})])
    visited = set()
    while pending:
        path, phase, previous = pending.popleft()
        parent = path[-1]
        for child in sorted(graph.nodes):
            if phase not in graph.edges.get((parent, child), ()):
                continue
            direct[child].add(parent)
            paths.setdefault(child, path + [child])
            if child in visited and previous <= ancestors[child]:
                continue
            visited.add(child)
            ancestors[child].update(previous)
            pending.append((path + [child], "run", ancestors[child] | {child}))
    return paths, {n: (direct[n] - {n}, ancestors[n] - {n}) for n in graph.nodes}


def test_generated_root_relative_queries():
    rng = random.Random(35)
    names = list("ABCDEFGH")
    roles = [frozenset(["build"]), frozenset(["run"]), frozenset(["build", "run"])]
    for i in range(80):
        edges = {(a, b): rng.choice(roles) for a in names for b in names if (i % 2 or a < b) and rng.random() < 0.24}
        roots = sorted(rng.sample(names, 3))
        g = api.Graph(roots, {key: {} for key in names}, edges, {})
        semantic = api.SemanticDiff(g, g)
        for role in ("build", "run"):
            ref = {root: reference(g, root, role) for root in roots}
            for name in names:
                expected = {root: paths[name] for root, (paths, _) in ref.items() if name in paths}
                paths = api.query_graph(g, "paths", element=name, scope=role)
                assert {row["target"]: row["nodes"] for row in paths["paths"]} == expected
                impact = api.consumers(g, name, scope=role)
                assert impact["affected_targets"] == list(expected)
                for row in impact["targets"]:
                    root = row["target"]
                    view = row["scopes"][role]
                    direct, all_parents = ref[root][1][name]
                    assert view["path"] == expected.get(root)
                    assert view["direct"] == sorted(direct)
                    assert view["transitive"] == sorted(all_parents - direct)
                    assert (role in semantic.roles(root, name)[0]) == (root in expected and name != root)
                for direct in (False, True):
                    rev = api.query_graph(g, "rdeps", element=name, scope=role, direct=direct)
                    wanted = set().union(*(r[1][name][0 if direct else 1] for r in ref.values()))
                    assert rev["consumers"] == sorted(wanted), (g, role, name, rev, wanted)

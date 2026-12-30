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
"""Check scoped consumer reports without using the production traversal helpers."""

import itertools
import random

import pytest

from bst_tools.tree import impact

from .test_semantic import graph


def reference(g, target, element, scope):
    # Relax all declared edges until both reachability and path order settle.
    # A phase is only needed to distinguish the first build hop from a revisit.
    paths = {(target, True): [target]}
    edges = set()
    changed = True
    while changed:
        changed = False
        for (parent, first), path in list(paths.items()):
            role = "build" if first and scope == "build" else "run"
            for (name, child), kinds in g.edges.items():
                if name != parent or (scope != "all" and role not in kinds):
                    continue
                edges.add((parent, child, first))
                candidate = [*path, child]
                old = paths.get((child, False))
                if old is None or (len(candidate), candidate) < (len(old), old):
                    paths[child, False] = candidate
                    changed = True
    path = [target] if target == element else paths.get((element, False))
    direct = {a for a, b, _ in edges if b == element} - {element}
    reachable = {(element, False)}
    while True:
        previous = len(reachable)
        reachable.update((a, first) for a, b, first in edges if (b, False) in reachable)
        if len(reachable) == previous:
            break
    others = {name for name, _ in reachable} - direct - {element}
    return {"path": path, "direct": sorted(direct), "transitive": sorted(others)}


def check(g, element, scope, roots):
    report = impact.consumers(g, element, scope=scope, targets=roots)
    roles = ("all", "build", "run") if scope == "all" else (scope,)
    rows = [{"target": t, "scopes": {s: reference(g, t, element, s) for s in roles}} for t in sorted(set(roots))]
    assert report["targets"] == rows
    assert report["affected_targets"] == [r["target"] for r in rows if r["scopes"][scope]["path"]]
    return {row["target"]: row["scopes"][scope] for row in rows}


@pytest.mark.parametrize("cyclic", [True, False])
def test_generated_graphs(cyclic):
    rng = random.Random(53)
    names = list("abcdefg")
    for _ in range(20):
        edges = {
            (a, b): rng.choice([("build",), ("run",), ("build", "run")])
            for a in reversed(names)
            for b in reversed(names)
            if (cyclic or a < b) and rng.random() < 0.3
        }
        g = graph(edges, targets=names, extra=names)
        roots = rng.sample(names, 3)
        for element in names:
            for scope in ("all", "build", "run"):
                check(g, element, scope, [*roots, roots[0]])


def test_build_revisit_zero_hop_and_consumer_cycle():
    g = graph(
        {
            ("a", "b"): ["build"],
            ("b", "a"): ["run"],
            ("a", "d"): ["run"],
            ("d", "c"): ["build", "run"],
            ("c", "d"): ["run"],
            ("q", "d"): ["build"],
            ("q", "a"): ["run"],
        },
        targets=["a", "d", "q", "b"],
    )
    views = check(g, "d", "build", g.targets)
    assert views["a"] == {"path": ["a", "b", "a", "d"], "direct": ["a", "c"], "transitive": ["b"]}
    assert views["d"] == {"path": ["d"], "direct": ["c"], "transitive": []}
    assert views["q"] == {"path": ["q", "d"], "direct": ["c", "q"], "transitive": []}
    assert views["b"]["path"] is None


def test_equal_length_paths_and_unrelated_branches():
    g = graph({(a, b): ["run", "build"] for a, b in ("rb", "ra", "az", "by", "yd", "zd", "qx", "xd")})
    views = check(g, "d", "all", ["r", "q"])
    assert views["r"] == {"path": ["r", "a", "z", "d"], "direct": ["y", "z"], "transitive": ["a", "b", "r"]}
    assert views["q"]["direct"] == ["x"]


@pytest.mark.parametrize("shared", [True, False])
def test_shared_and_disjoint_reports(shared):
    roots = ["a", "b", "c"]
    edges = {(root, "x" if shared else lib): ["build"] for root, lib in zip(roots, "xyz")}
    if shared:
        edges.update({("x", "y"): ["run"], ("y", "z"): ["run"]})
    g = graph(edges, targets=roots)
    for element in "xyz":
        check(g, element, "all", roots)


@pytest.mark.parametrize("size", [250, 500, 1000, 2000])
@pytest.mark.parametrize("shared", [True, False])
def test_pruning_bounds_and_repeat(monkeypatch, size, shared):
    roots = [f"r{i}" for i in range(size)]
    libs = [f"c{i}" for i in range(size)]
    edges = {(root, libs[0 if shared else i]): ["build"] for i, root in enumerate(roots)}
    if shared:
        edges.update({pair: ["run"] for pair in itertools.pairwise(libs)})
    g = graph(edges, targets=roots)
    counts = []
    prune = impact._consumer_edges

    class Counted(dict):
        visits = 0

        def __getitem__(self, state):
            self.visits += 1
            return super().__getitem__(state)

    def counted(incoming, *args):
        reverse = Counted(incoming)
        forward = Counted(prune(reverse, *args))
        assert reverse.visits == 1
        counts.append(forward)
        return forward

    monkeypatch.setattr(impact, "_consumer_edges", counted)
    for i in (0, 0) if shared else (0, 0, 1):
        result = impact.consumers(g, libs[i], scope="build")
        reached = roots if shared else [roots[i]]
        assert result["affected_targets"] == sorted(reached)
        forward = counts[-1]
        assert len(forward) == len(reached) + 1
        assert sum(map(len, forward.values())) == len(reached)
        assert forward.visits == 2 * len(reached)
    assert len(counts) == (2 if shared else 3)

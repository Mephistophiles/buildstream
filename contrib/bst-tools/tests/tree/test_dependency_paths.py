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
"""Cross-check live path queries against saved graphs and an independent forward search."""

import random
from collections import Counter, deque

import pytest

from bst_tools.core.project import Graph as LiveGraph
from bst_tools.core.project import Paths
from bst_tools.tree.model import Graph


def reference(nodes, root, scope):
    result = {root: [root]}
    pending = deque([([root], scope)])
    seen = {(root, scope)}
    while pending:
        path, phase = pending.popleft()
        node = nodes[path[-1]]
        choices = set(node["build-deps"]) if phase in ("all", "build") else set()
        if phase in ("all", "run"):
            choices.update(node["runtime-deps"])
        following = "all" if phase == "all" else "run"
        for child in sorted(choices):
            if (child, following) in seen:
                continue
            seen.add((child, following))
            result.setdefault(child, [*path, child])
            pending.append(([*path, child], following))
    return result


def compare(names, edges, roots):
    nodes = {name: {"build-deps": [], "runtime-deps": []} for name in names}
    for (parent, child), kinds in edges.items():
        for role in kinds:
            nodes[parent]["build-deps" if role == "build" else "runtime-deps"].append(child)
    contents = {name: {"kind": "manual", "key": None, "workspace": False, "source_info": None} for name in names}
    saved = Graph.from_dict(Graph(roots, contents, edges, {}).as_dict())
    for scope in ("all", "build", "run", "none"):
        live = LiveGraph(nodes, roots, set(names), scope)
        # "none" is specific to the live CLI, with no dependency edges.
        view = saved.scoped(scope) if scope != "none" else Graph(roots, contents, {}, {})
        expected = [reference(nodes, root, scope) for root in roots]
        for name in [*names, "missing", *reversed(names)]:
            answer = [paths[name] for paths in expected if name in paths]
            assert live.paths(name) == view.paths_to(name) == answer, (scope, roots, name, edges)


@pytest.mark.parametrize("cyclic", [False, True])
def test_generated_graphs(cyclic):
    rng = random.Random(44)
    names = list("abcdefgh")
    for _ in range(25):
        edges = {
            (a, b): rng.choice([("build",), ("run",), ("build", "run")])
            for a in reversed(names)
            for b in reversed(names)
            if (cyclic or a < b) and rng.random() < 0.32
        }
        compare(names, edges, sorted(rng.sample(names, 3)))
        compare(names, edges, [rng.choice(names)])


def test_build_revisit_and_zero_hop_win():
    edges = {("A", "B"): ("build",), ("B", "A"): ("run",), ("A", "C"): ("run",)}
    compare("ABC", edges, ["A", "B"])
    nodes = {
        "A": {"build-deps": ["B"], "runtime-deps": ["C"]},
        "B": {"build-deps": [], "runtime-deps": ["A"]},
        "C": {"build-deps": [], "runtime-deps": []},
    }
    for roots in (["A"], ["A", "B"]):
        paths = Paths.for_scope(nodes, roots, "build")
        assert paths.to("A") == [["A"]]
        assert paths.to("C") == [["A", "B", "A", "C"]]


def test_diamond_prefers_first_forward_child_even_when_last_hop_sorts_later():
    dual = ("run", "build")
    edges = {(a, b): dual for a, b in ("rb", "ra", "az", "by", "yd", "zd", "sr")}
    compare("rsabyzd", edges, ["r", "s"])
    # The plain constructor preserves caller-defined child order and root order.
    paths = Paths({"r": ["b", "a"], "a": ["d"], "b": ["d"], "d": []}, ["b", "r"])
    assert paths.to("d") == [["b", "d"], ["r", "b", "d"]]
    custom = Paths({"r": ["d"], "a": ["r"], "d": []}, ["r", "a"], {"r": ["a"], "a": []})
    assert custom.to("d") == [["r", "a", "r", "d"]]


@pytest.mark.parametrize("size", [500, 1000, 2000])
@pytest.mark.parametrize("shared", [False, True])
def test_lazy_linear_index_and_one_destination_cache(size, shared):
    visits = Counter()

    class Nodes(dict):
        def __getitem__(self, name):
            visits[name] += 1
            return super().__getitem__(name)

    roots = [f"r{i}" for i in range(size)]
    chain = [f"c{i}" for i in range(size)]
    nodes = Nodes()
    for i, root in enumerate(roots):
        nodes[root] = {"build-deps": [chain[0 if shared else i]], "runtime-deps": []}
        nodes[chain[i]] = {"build-deps": [], "runtime-deps": chain[i + 1 : i + 2] if shared else []}
    paths = Paths.for_scope(nodes, roots, "build")
    assert not visits and paths._incoming is None
    assert paths.to("missing") == [] and not visits

    expected = [[root, chain[0]] for root in roots] if shared else [[roots[0], chain[0]]]
    result = paths.to(chain[0])
    assert result == expected
    assert visits == Counter(nodes.keys())
    assert sum(map(len, paths._incoming.values())) == (2 * size - 1 if shared else size)
    assert len(paths._links) == (size + 1 if shared else 2)
    assert paths._parents is None

    cache = paths._links
    result[0].clear()
    assert paths.to(chain[0]) == expected and paths._links is cache
    for i in range(1, 5):
        result = paths.to(chain[i])
        assert result[0] == ([roots[0], *chain[: i + 1]] if shared else [roots[i], chain[i]])
        assert len(paths._links) == (size + i + 1 if shared else 2)
    assert visits == Counter(nodes.keys())
    assert paths.to(chain[0]) == expected and paths._links is not cache


def test_single_root_reuses_one_forward_walk():
    nodes = {i: {"build-deps": [], "runtime-deps": [i + 1] if i < 1500 else []} for i in range(1501)}
    paths = Paths.for_scope(nodes, [0], "run")
    assert paths._parents is None
    assert paths.to(1500) == [list(range(1501))]
    parents = paths._parents
    assert paths.to(1) == [[0, 1]]
    assert paths._parents is parents and paths._incoming is None


def test_deep_multi_root_path_is_iterative():
    chain = [str(i) for i in range(1600)]
    graph = {name: chain[i + 1 : i + 2] for i, name in enumerate(chain)}
    graph["other"] = [chain[1]]
    paths = Paths(graph, ["other", chain[0]])
    assert paths.to(chain[-1]) == [["other", *chain[1:]], chain]

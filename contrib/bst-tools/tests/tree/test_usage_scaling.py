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
"""Parity of shared-root propagation and filtered trace replay."""

import io
import json
import random
import weakref
from collections import Counter, defaultdict, deque
from pathlib import Path

import pytest

from bst_tools.tree import trace
from bst_tools.tree.model import Graph
from bst_tools.tree.usage import _routes, analyze

HEADER, START, LIB, REQUEST, ACTION, OPEN, FINISH, STATS, END = [
    json.loads(line) for line in (Path(__file__).parent / "contracts/trace.jsonl").read_bytes().splitlines()
]


def reference_routes(adjacency, consumer, staged):
    """Independently follow runtime edges from each direct build input."""
    roles = {}
    paths = {}
    roots = defaultdict(list)
    for root, kinds in adjacency[consumer]:
        if "build" not in kinds:
            continue
        roles[root] = sorted(kinds)
        paths[root] = [consumer, root]
        pending = deque([[consumer, root]])
        seen = {root}
        while pending:
            path = pending.popleft()
            if path[-1] in staged:
                roots[path[-1]].append(root)
                paths.setdefault(path[-1], path)
            for child, types in adjacency[path[-1]]:
                if child not in seen and "run" in types:
                    seen.add(child)
                    pending.append([*path, child])
    return roles, paths, roots


def test_routes_match_per_root_walk():
    rng = random.Random(36)
    nodes = list("abcdefghij")
    roles = [frozenset(["build"]), frozenset(["run"]), frozenset(["build", "run"])]
    for _ in range(100):
        edges = {(a, b): rng.choice(roles) for a in nodes for b in nodes if rng.random() < 0.26}
        adjacency = Graph(nodes, {n: {} for n in nodes}, edges, {}).adjacency()
        for consumer in nodes:
            staged = set(rng.sample(nodes, rng.randrange(len(nodes) + 1)))
            assert _routes(adjacency, consumer, staged) == reference_routes(adjacency, consumer, staged)


def test_shared_chain_expanded_once_with_cycles_and_dual_roots():
    visits = Counter()

    class CountingGraph(dict):
        def __getitem__(self, name):
            visits[name] += 1
            return super().__getitem__(name)

    roots = [f"r{i:04}" for i in range(1000)]
    chain = [f"lib{i:04}" for i in range(1500)]
    run = frozenset(["run"])
    graph = CountingGraph(app=[(root, frozenset(["build", "run"])) for root in roots])
    graph.update({root: [(chain[0], run)] for root in roots})
    for i, name in enumerate(chain[:-1]):
        graph[name] = [(chain[i + 1], run)]
    graph[chain[-1]] = [(roots[1], run)]
    graph[roots[-1]].append((chain[-1], run))
    visits.clear()
    _, paths, suppliers = _routes(graph, "app", {chain[-1], roots[1]})
    assert visits == Counter(graph.keys())
    assert suppliers == {chain[-1]: roots, roots[1]: roots}
    # A direct root wins over a transitive path. The earlier witness for
    # a library wins over a shorter path from a later root.
    assert paths[roots[1]] == ["app", roots[1]]
    assert paths[chain[-1]] == ["app", roots[0], *chain]


def other(*rows):
    return [{**row, "attempt": 2} for row in rows]


def journal(*rows):
    return io.BytesIO(b"".join(map(trace.encode, rows)))


@pytest.mark.parametrize("footer", [[STATS, END], [{"kind": "stats", "dropped": 3}, END], [{**END, "exit_code": 130}]])
def test_filtered_attempts_match_full_replay(footer):
    retry = [{**row, "attempt": 3} for row in (START, LIB, ACTION, OPEN, FINISH)]
    noise = other({**START, "element": "other.bst"}, LIB, REQUEST, ACTION, OPEN)
    rows = (HEADER, START, LIB, ACTION, *noise, OPEN, {**FINISH, "status": "failed"}, *retry, *other(FINISH), *footer)
    for replay, single, multiple in [(trace.replay, "element", "elements"), (analyze, "consumer", "consumers")]:
        full = replay(journal(*rows))
        full["attempts"] = [row for row in full["attempts"] if row["element"] == START["element"]]
        for options in ({single: START["element"]}, {multiple: {START["element"]}}):
            if replay is analyze:
                full["filters"]["consumer"] = options.get("consumer")
            assert replay(journal(*rows), **options) == full


@pytest.mark.parametrize(
    "events",
    [
        [ACTION, OPEN],
        [LIB, ACTION, {**OPEN, "path": "/missing"}],
        [LIB, ACTION, {**OPEN, "operation": "unknown"}],
        [LIB, ACTION, {**OPEN, "operation": "read"}],
        [LIB, {**ACTION, "mode": "remote"}, OPEN],
        [LIB, ACTION, ACTION],
        [LIB, {**ACTION, "tracer": "unknown"}],
        [{**REQUEST, "integration": 3}],
        [{"kind": "gap", "reason": "unresolved-syscalls", "count": -1}],
        [{**FINISH, "digest": False}],
        [FINISH, ACTION],
        [FINISH, START],
        [{**LIB, "paths": ["/../no"]}],
        [{"kind": "unknown"}],
    ],
)
def test_rejected_unselected_events_match_full_replay(events):
    # The selected attempt already owns the same path. Another attempt cannot borrow it.
    rows = (HEADER, START, LIB, ACTION, OPEN, *other({**START, "element": "other.bst"}, *events), FINISH, STATS, END)
    with pytest.raises(ValueError) as full:
        trace.replay(journal(*rows))
    with pytest.raises(ValueError) as filtered:
        trace.replay(journal(*rows), element=START["element"])
    assert str(filtered.value) == str(full.value)


@pytest.mark.parametrize("footer", [[], [END], [STATS, ACTION, END], [STATS, END, START]])
def test_bad_footer_still_fails_after_selected_finish(footer):
    rows = (HEADER, START, LIB, ACTION, OPEN, FINISH, *other({**START, "element": "other.bst"}), *footer)
    with pytest.raises(ValueError) as full:
        trace.replay(journal(*rows))
    with pytest.raises(ValueError) as filtered:
        analyze(journal(*rows), consumer=START["element"])
    assert str(filtered.value) == str(full.value)


@pytest.mark.parametrize("options", [{"consumer": "app.bst"}, {"provider": "lib.bst"}, {"filename": OPEN["path"]}])
def test_hidden_inputs_released_before_finish(monkeypatch, options):
    class Operation(str):
        pass

    # Weak references let us check retention without a machine-specific RSS threshold.
    def records(stream, limit, batch):
        yield HEADER
        yield START
        yield LIB
        yield ACTION
        yield OPEN
        separate = "consumer" in options
        if separate:
            yield {**START, "element": "other.bst", "attempt": 2}
        index = 2 if separate else 1
        yield {**LIB, "attempt": index, "provider": "other.bst", "paths": ["/other"]}
        if separate:
            yield {**ACTION, "attempt": index}
        op = Operation("openat")
        ref = weakref.ref(op)
        yield {**OPEN, "attempt": index, "path": "/other", "operation": op}
        del op
        yield {**REQUEST, "attempt": index}
        assert ref() is None
        if separate:
            yield {**FINISH, "attempt": index}
        yield FINISH
        yield STATS
        yield END

    monkeypatch.setattr(trace, "records", records)
    (item,) = analyze(None, **options)["attempts"]
    (row,) = item["dependencies"]
    assert row["provider"] == "lib.bst" and len(row["inputs"]) == 1


def test_hidden_inputs_preserve_coverage_metadata_and_provider_status():
    lib = {**LIB, "paths": [OPEN["path"], "/hidden"]}
    for operation, status in (("read", "observed"), ("statx", "unknown")):
        rows = (
            {**HEADER, "observer": "file-access"},
            START,
            lib,
            ACTION,
            {**OPEN, "path": "/hidden", "operation": operation},
            FINISH,
            STATS,
            END,
        )
        (item,) = analyze(journal(*rows), filename=OPEN["path"])["attempts"]
        (row,) = item["dependencies"]
        assert item["coverage"] == "partial"
        assert not row["file_events"] and not row["inputs"]
        assert row["status"] == status
        assert ("metadata-probe" in row["reasons"]) == (operation == "statx")

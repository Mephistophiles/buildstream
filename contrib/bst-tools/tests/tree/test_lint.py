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
import itertools
import json
import random
import sys

import pytest
from .test_semantic import graph

from bst_tools.tree.lint import check, main, policy
from bst_tools.tree.traversal import alternatives
from bst_tools.tree.model import write_snapshot
from bst_tools.tree.traversal import reachable


def fixture():
    return graph(
        {
            ("image", "sdk"): ["build"],
            ("image", "app"): ["run"],
            ("sdk", "cc"): ["build"],
            ("sdk", "lib"): ["run"],
            ("app", "gcc"): ["run"],
            ("app", "lib"): ["run"],
            ("app", "skip"): ["run"],
            ("extra", "extra"): ["build"],
        },
        targets=["image", "sdk"],
    )


def test_scoped_rules_and_cli(tmp_path, monkeypatch, capsys):
    g = fixture()
    config = tmp_path / "lint.yml"
    config.write_text("""version: 1
rules:
  - id: no-gcc
    type: runtime-tool
    targets: [image]
    match: ['*cc', skip]
    exclude: [skip]
  - id: toolchain
    type: forbidden-dependency
    scope: build
    match: [cc, lib]
    severity: warning
  - id: direct
    type: forbidden-dependency
    match: [gcc]
    direct: true
  - id: inactive
    type: cycle
    targets: [other]
""")

    def stop(*a, **k):
        pytest.fail("live access")

    monkeypatch.setattr("bst_tools.tree.lint.capture", stop)
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(g.as_dict())))
    assert main(["--snapshot", "-", "--config", str(config), "--format", "json"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["summary"] == {"error": 1, "warning": 2}
    assert report["applied"]["inactive"] == []
    assert [r["path"] for r in report["findings"]] == [["image", "app", "gcc"], ["image", "sdk", "lib"], ["sdk", "cc"]]
    path = tmp_path / "snap.json"
    write_snapshot(g, path)
    args = ["--config", str(config), "--snapshot", str(path)]
    assert main(args + ["--target", "sdk"]) == 0
    assert "warning [toolchain]" in capsys.readouterr().out
    assert main(args + ["sdk", "--fail-on", "warning"]) == 1
    assert main(args + ["--fail-on", "never"]) == 0
    for invalid in (["missing"], ["-C", "."], ["-o", "opt", "v"]):
        assert main(args + invalid) == 2


def test_cycle_witnesses_are_real_and_target_relative():
    g = fixture()
    g.edges["lib", "image"] = frozenset(["build"])
    result = check(g, policy(), ["image"])
    cycles = [f for f in result["findings"] if f["type"] == "cycle"]
    assert len(cycles) == 1 and result["failed"]
    path = cycles[0]["path"]
    assert path[0] == path[-1] and len(path) > 2
    assert all(edge in g.edges for edge in itertools.pairwise(path))
    assert check(g, policy(), ["extra"])["findings"][0]["path"] == ["extra", "extra"]
    deep = graph({(str(i), str(i + 1)): ["run"] for i in range(3000)}, targets=["0"])
    deep.edges["3000", "0"] = frozenset(["run"])
    assert len(check(deep, policy())["findings"][0]["path"]) == 3002


def test_redundant_edges_preserve_each_role_and_never_edit():
    g = fixture()
    g.edges["image", "lib"] = frozenset(["build", "run"])
    g.edges["image", "cc"] = frozenset(["build"])
    original = copy.deepcopy(g.as_dict())
    report = check(g, policy(), ["image"])
    assert not report["failed"]
    assert [(f["scope"], f["path"]) for f in report["findings"]] == [
        ("build", ["image", "sdk", "lib"]),
        ("run", ["image", "app", "lib"]),
    ]
    assert original == g.as_dict()


def test_alternatives_match_removing_each_declaration():
    rng = random.Random(18)
    for _ in range(70):
        names = list("abcdef")
        g = graph(
            {
                (a, b): rng.choice([["build"], ["run"], ["build", "run"]])
                for a in names
                for b in names
                if rng.random() < 0.36
            },
            targets=names,
        )
        for role in ("build", "run"):
            for root in names:
                expected = set()
                for (parent, child), types in g.edges.items():
                    if parent != root or parent == child or role not in types:
                        continue
                    adj = g.adjacency()
                    # The alternate route may not revisit the parent and switch phase.
                    for n in names:
                        adj[n] = [(c, k) for c, k in adj[n] if c != root and (n, c) != (parent, child)]
                    if child in reachable(adj, root, role):
                        expected.add(child)
                paths = list(alternatives(g.adjacency(), root, role))
                assert {path[-1] for path in paths} == expected
                for path in paths:
                    assert len(path) == len(set(path)) and len(path) > 2
                    assert role in g.edges[path[0], path[1]]
                    assert all("run" in g.edges[p, c] for p, c in itertools.pairwise(path[1:]))


@pytest.mark.parametrize(
    "bad",
    [
        "[]",
        "[1]",
        "[{id: x, type: unknown}]",
        "[{id: a, type: cycle, severity: info}]",
        "[{id: a, type: cycle, scope: all}]",
        "[{id: x, type: runtime-tool}]",
        "[{id: x, type: runtime-tool, match: '*'}]",
        "[{id: x, type: forbidden-dependency, match: [a], direct: 1}]",
        "[{id: a, type: cycle},{id: a, type: cycle}]",
        "[{id: a, type: cycle, type: cycle}]",
        "[",
    ],
)
def test_policy_errors_fail_before_live_capture(bad, tmp_path, monkeypatch, capsys):
    path = tmp_path / "policy.yml"
    path.write_text("version: 1\nrules: " + bad)
    monkeypatch.setattr("bst_tools.tree.lint.capture", lambda *a, **k: pytest.fail("live access"))
    assert main(["image", "--config", str(path)]) == 2
    assert "bst-lint:" in capsys.readouterr().err


def test_live_resolved_roots_and_options(monkeypatch, capsys):
    def capture(targets, directory, options, **kwargs):
        assert targets == ["link"] and directory == "/p" and options == [["arch", "arm"]]
        return fixture()

    monkeypatch.setattr("bst_tools.tree.lint.capture", capture)
    assert main(["link", "-C", "/p", "-o", "arch", "arm", "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["targets"] == ["image", "sdk"]

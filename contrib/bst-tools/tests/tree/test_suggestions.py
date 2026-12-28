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
import json
import random

import pytest

from bst_tools.tree.impact import simulate
from bst_tools.tree.model import write_snapshot
from bst_tools.tree.optimize import main, optimize, render
from bst_tools.tree.suggestions import validate
from .test_optimize import history, project
from .test_semantic import graph


def test_recheck_witnesses_after_combining_edits():
    # The original shortest witness for app -> lib uses mid -> lib, which
    # will itself be removed. The final witness must go through helper.
    g = graph(
        {
            ("app", "mid"): ["build", "run"],
            ("app", "lib"): ["build", "run"],
            ("mid", "helper"): ["run"],
            ("mid", "lib"): ["run"],
            ("helper", "lib"): ["run"],
            ("app", "other"): ["build", "run"],
            ("mid", "other"): ["build"],
        }
    )
    origin = {"file": "includes/libs.yml", "line": 12, "column": 4}
    g.provenance = {"app": {"dependency_origins": {"lib": origin}}}
    g.cache_state = dict.fromkeys(g.nodes, "cached")
    original = copy.deepcopy(g.as_dict())
    r = optimize(g, suggest=True, history=history(dict.fromkeys(g.nodes, 1)), jobs=2, explain="lib")
    assert original == g.as_dict()
    assert r["suggestions"]["total"] == 2
    first, second = r["suggestions"]["edits"]
    assert first["path"] == ["app", "lib"]
    assert first["action"] == "remove-edge" and first["remaining"] == []
    assert first["removed_roles"] == ["build", "run"]
    assert first["origin"] == origin
    assert first["alternatives"] == dict.fromkeys(["build", "run"], ["app", "mid", "helper", "lib"])
    assert second["path"] == ["app", "mid", "lib"]
    assert second["origin"] is None
    assert second["alternatives"] == {"run": ["mid", "helper", "lib"]}
    assert r["scenario"]["after"] == r["scenario"]["before"]
    assert first["savings"]["rebuild_avoided"]["elements"] == []
    assert second["savings"]["scheduled_saved_seconds"] == 0
    assert "includes/libs.yml:12:4" in render(r)
    limited = optimize(g, suggest=True, limit=1)
    assert limited["suggestions"]["total"] == 2
    assert limited["scenario"]["removed_roles"] == [{"from": "app", "to": "lib", "roles": ["build", "run"]}]
    assert limited["suggestions"]["edits"][0]["alternatives"]["build"] == ["app", "mid", "lib"]
    with pytest.raises(ValueError, match="lose build"):
        validate(r["suggestions"], g.adjacency(), simulate(g, remove_edges=[("app", "lib"), ("app", "mid")]))


def test_preserve_one_role_multiple_roots_and_no_suggestions():
    g = project()
    r = optimize(g, suggest=True)
    (edit,) = r["suggestions"]["edits"]
    assert edit["action"] == "remove-role" and edit["remaining"] == ["run"]
    assert edit["alternatives"] == {"build": ["image", "tool", "lib"]}
    assert edit["savings"]["avoided"]["serial_seconds"] == 0
    assert edit["savings"]["critical_path_saved_seconds"] is None
    other = optimize(g, ["other"], suggest=True)
    assert other["suggestions"]["edits"] == [] and "scenario" not in other
    assert "suggestions" not in optimize(g)
    g = graph({("app", "lib"): ["build", "run"], ("app", "mid"): ["run"], ("mid", "lib"): ["run"]})
    (edit,) = optimize(g, suggest=True)["suggestions"]["edits"]
    assert edit["remaining"] == ["build"]


def test_review_build_shared_inputs_and_nonadditive_work():
    g = graph(
        {
            ("app", "compiler"): ["build"],
            ("app", "linker"): ["build"],
            ("compiler", "lib"): ["run"],
            ("linker", "lib"): ["run"],
            ("lib", "bootstrap"): ["build"],
            ("app", "data"): ["run"],
        }
    )
    times = history({"compiler": 3, "linker": 6, "lib": 5, "bootstrap": 10, "data": 3, "app": 2})
    result = optimize(g, history=times, suggest_build="app", jobs=2, explain="lib")
    review = result["suggestions"]
    assert review["lost_build_inputs"] == ["compiler", "lib", "linker"]
    linker, compiler = review["edits"]
    assert linker["to"] == "linker" and linker["lost_build_inputs"] == ["linker"]
    assert linker["savings"]["avoided"]["serial_seconds"] == 6
    assert compiler["savings"]["avoided"]["serial_seconds"] == 3
    assert compiler["savings"]["rebuild_avoided"]["elements"] == []
    assert result["scenario"]["rebuild_avoided"]["elements"] == ["app", "lib"]
    assert result["scenario"]["avoided"]["serial_seconds"] == 24
    assert (
        result["scenario"]
        == optimize(g, history=times, jobs=2, explain="lib", remove_edges=[("app", "compiler"), ("app", "linker")])[
            "scenario"
        ]
    )
    top = optimize(g, history=times, suggest_build="app", limit=1)
    assert top["scenario"]["avoided"]["elements"] == ["linker"]
    assert top["suggestions"]["total"] == 2
    assert "can break the build" in render(result)
    protected = optimize(g, ["app", "lib"], suggest_build="app", history=history({"linker": 0}))
    assert protected["scenario"]["avoided"]["elements"] == ["compiler", "linker"]
    assert protected["scenario"]["avoided"]["serial_seconds"] is None
    assert protected["scenario"]["avoided"]["known_seconds"] == 0


def test_review_build_preserves_runtime_but_can_shorten_critical_path():
    g = graph({("app", "tool"): ["build", "run"], ("tool", "base"): ["build"]})
    result = optimize(
        g, suggest_build="app", history=history({"app": 10, "tool": 7, "base": 2}), jobs=2, explain="base"
    )
    (edit,) = result["suggestions"]["edits"]
    assert edit["remaining"] == ["run"]
    assert edit["alternatives"] == {"build": None}
    assert edit["savings"]["avoided"]["count"] == 0
    assert edit["savings"]["critical_path_saved_seconds"] == 9
    assert edit["savings"]["scheduled_saved_seconds"] == 9
    assert edit["savings"]["rebuild_avoided"]["elements"] == ["app"]
    assert result["scenario"]["after"]["count"] == 3


def test_random_combined_edits_preserve_every_consumers_inputs():
    rng = random.Random(13)
    names = list("abcdefghijkl")
    for _ in range(60):
        g = graph(
            {
                (a, b): rng.choice([["build"], ["run"], ["build", "run"]])
                for i, a in enumerate(names)
                for b in names[i + 1 :]
                if rng.random() < 0.45
            },
            targets=["a", "c"],
            extra=names,
        )
        report = optimize(g, suggest=True, limit=None)

        def scope(edges, parent, role):
            direct = {b for (a, b), types in edges.items() if a == parent and role in types}
            result = set(direct)
            while direct:
                current = direct.pop()
                for (a, b), types in edges.items():
                    if a == current and "run" in types and b not in result:
                        direct.add(b)
                        result.add(b)
            return result

        edited = dict(g.edges)
        for edit in report["suggestions"]["edits"]:
            edge = edit["from"], edit["to"]
            if edit["remaining"]:
                edited[edge] = set(edit["remaining"])
            else:
                del edited[edge]
        for name in names:
            for role in ("build", "run"):
                assert scope(g.edges, name, role) == scope(edited, name, role)
        if "scenario" in report:
            assert report["scenario"]["avoided"]["count"] == 0


def test_cli_options_and_read_only_snapshot(tmp_path, capsys, monkeypatch):
    g = project()
    path = tmp_path / "input.bstsnap"
    write_snapshot(g, path)
    original = path.read_bytes()
    args = ["--snapshot", str(path)]
    assert main([*args, "--suggest", "--check", "--format", "json"]) == 1
    assert json.loads(capsys.readouterr().out)["suggestions"]["total"] == 1
    assert main([*args, "--suggest-build", "image", "--top", "1"]) == 0
    assert "Suggested edits (1 of 2)" in capsys.readouterr().out
    for extra in (
        ["--suggest", "--remove", "lib"],
        ["--suggest", "--provenance"],
        ["--suggest-build", "tool", "--target", "other"],
        ["--suggest", "-j", "3"],
    ):
        assert main([*args, *extra]) == 2
        assert not capsys.readouterr().out
    assert main(["--series", str(path), str(path), "--suggest"]) == 2
    assert path.read_bytes() == original

    def live(*args, **kwargs):
        assert kwargs["provenance"]
        return g

    monkeypatch.setattr("bst_tools.tree.optimize.capture", live)
    assert main(["image", "--suggest", "--provenance"]) == 0
    assert "image -> tool -> lib" in capsys.readouterr().out

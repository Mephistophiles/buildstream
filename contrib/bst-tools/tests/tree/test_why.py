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

import pytest
from .test_impact import example
from .test_input_diff import pair
from .test_semantic import graph

from bst_tools.tree.model import Graph, write_snapshot
from bst_tools.tree.why import explain_why, main, render


def test_target_relative_roles_witnesses_and_all_introducers():
    g = example()
    rows = explain_why(g, "lib")["targets"]
    image, sdk = rows
    assert image["target"] == "image" and image["roles"] == ["build", "run"]
    assert image["scopes"]["build"]["path"] == ["image", "debug", "lib"]
    assert [e["from"] for e in image["scopes"]["build"]["introducers"]] == ["debug", "sdk"]
    assert [e["from"] for e in image["scopes"]["run"]["introducers"]] == ["debug"]
    assert sdk["roles"] == ["run"] and sdk["scopes"]["build"]["path"] is None
    assert image["scopes"]["build"]["edges"][0]["types"] == ["build", "run"]
    assert image["scopes"]["build"]["edges"][0]["origin"] is None
    report = explain_why(g, "clang")
    assert report["targets"][0]["reachable"] and report["targets"][0]["roles"] == []
    assert "Full graph only" in render(report)
    assert report["targets"][1]["roles"] == ["build"]


def test_back_edges_do_not_introduce_element():
    g = graph({("app", "lib"): ["run"], ("lib", "a"): ["run"], ("a", "lib"): ["run"]})
    (row,) = explain_why(g, "lib")["targets"]
    assert [e["from"] for e in row["scopes"]["run"]["introducers"]] == ["app"]
    assert explain_why(g, "app")["targets"][0]["is_target"]
    assert explain_why(g, "lib", targets=["a"])["targets"][0]["roles"] == ["run"]


def test_snapshot_origins_are_optional_and_validated():
    g, _ = pair()
    name = "app.bst"
    g.nodes["base"] = dict(g.nodes[name])
    g.details["base"] = copy.deepcopy(g.details[name])
    g.provenance["base"] = dict(g.provenance[name], element="base")
    g.edges[name, "base"] = frozenset(["build"])
    assert "app.bst:12" not in render(explain_why(Graph.from_dict(g.as_dict()), "base"))
    origin = {"file": "shared.yml", "line": 7, "column": 4, "synthetic": False}
    g.provenance[name]["dependency_origins"] = {"base": origin}
    report = explain_why(Graph.from_dict(g.as_dict()), "base")
    assert report["targets"][0]["scopes"]["build"]["edges"][0]["origin"] == origin
    assert "shared.yml:7:4" in render(report)
    origin["line"] = False
    with pytest.raises(ValueError, match="source location"):
        Graph.from_dict(g.as_dict())


def test_why_offline_stdin_and_exit_codes(monkeypatch, tmp_path, capsys):
    path = tmp_path / "snapshot.json"
    write_snapshot(example(), path)
    monkeypatch.setattr("bst_tools.tree.why.capture", lambda *a, **k: pytest.fail("live access"))
    assert main(["image", "clang", "--snapshot", str(path), "--scope", "build"]) == 1
    assert "Unreachable" in capsys.readouterr().out
    monkeypatch.setattr("sys.stdin", io.StringIO(path.read_text()))
    assert main(["lib", "--snapshot", "-", "--target", "image", "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["targets"][0]["target"] == "image"
    for extra in (["missing"], ["lib", "--target", "missing"], ["lib", "-C", "."], ["lib", "--provenance"]):
        assert main(["--snapshot", str(path), *extra]) == 2
        assert not capsys.readouterr().out


def test_live_query_forwards_options_and_uses_resolved_targets(monkeypatch, capsys):
    def capture(targets, directory, options, **kwargs):
        assert targets == ["link"] and directory == "/project"
        assert options == [["arch", "aarch64"]] and kwargs["provenance"]
        g = example()
        g.targets = ["image"]
        return g

    monkeypatch.setattr("bst_tools.tree.why.capture", capture)
    assert main(["link", "lib", "--provenance", "-C", "/project", "-o", "arch", "aarch64"]) == 0
    output = capsys.readouterr().out
    assert "Also introduced by" in output and "sdk -> lib [run]" in output

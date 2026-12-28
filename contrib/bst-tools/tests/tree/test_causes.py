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

from .test_input_diff import pair
from .test_semantic import graph

from bst_tools.tree.causes import render_groups
from bst_tools.tree.diff_cli import explain_main
from bst_tools.tree.explain import analyze
from bst_tools.tree.model import DETAIL_FIELDS, write_snapshot


def test_overlapping_candidates_ignore_preview_limits_and_runtime_only_edges():
    old = graph(
        {
            ("app", "mid"): ["build"],
            ("mid", "lib"): ["build"],
            ("app", "second"): ["build"],
            ("app", "runtime"): ["run"],
        }
    )
    new = copy.deepcopy(old)
    for node in new.nodes.values():
        node["key"] = "b"
    for name in ("lib", "second", "runtime"):
        new.nodes[name]["workspace"] = True
    report = analyze(old, new, grouped=True, limit=1)
    groups = {g["evidence"]["element"]: g for g in report["groups"]}
    assert groups["lib"]["consumers"] == ["app", "mid"]
    assert groups["lib"]["targets"] == ["app"]
    assert groups["second"]["consumers"] == ["app"]
    assert groups["runtime"]["consumers"] == []
    assert report["multiple"] == ["app"] and report["unexplained"] == []
    app = report["records"][0]
    assert len(app["group_ids"]) == 2 and len(app["candidates"]) == 1
    new.metadata["strict"] = False
    report = analyze(old, new, grouped=True)
    assert report["unexplained"] == ["app", "mid"]
    assert "Context metadata" in render_groups(report)


def test_no_root_in_cycle_and_unresolved_keys():
    old = graph({("app", "tool"): ["build"], ("tool", "app"): ["build"]})
    new = copy.deepcopy(old)
    for node in new.nodes.values():
        node["key"] = "b"
    report = analyze(old, new, grouped=True)
    assert report["groups"] == [] and report["unexplained"] == ["app", "tool"]
    new.nodes["tool"]["workspace"] = True
    assert analyze(old, new, grouped=True)["groups"][0]["consumers"] == ["app"]
    new.nodes["tool"]["key"] = None
    assert analyze(old, new, grouped=True)["unexplained"] == ["app"]


def test_shared_typed_inputs_preserve_missing_false_null_and_zero():
    old = graph({("app", "lib"): ["build"]}, extra=["other"])
    old.details = {n: {f: {} for f in DETAIL_FIELDS} for n in old.nodes}
    for name, details in old.details.items():
        details["config"] = {"a": False if name != "other" else 0}
    new = copy.deepcopy(old)
    for details in new.details.values():
        details["config"] = {"a": None, "b": None}
    report = analyze(old, new, grouped=True, limit=1)
    assert len(report["groups"]) == 3
    assert report["groups"][0]["count"] == 3
    assert report["groups"][0]["evidence"]["old"] == {"present": False}
    assert report["groups"][1]["elements"] == ["app", "lib"]
    assert report["groups"][1]["evidence"]["old"]["value"] is False
    assert report["multiple"] == ["app", "lib", "other"]


def test_direct_substitutions_preserve_evidence_and_respect_origin():
    old, new = pair()
    for g in (old, new):
        g.nodes["other"] = dict(g.nodes["app.bst"])
        g.details["other"] = copy.deepcopy(g.details["app.bst"])
        g.provenance["other"] = dict(copy.deepcopy(g.provenance["app.bst"]), element="other")
    report = analyze(old, new, grouped=True, history=True)
    (group,) = report["groups"]
    assert group["evidence"]["path"] == "/vars/flags"
    assert group["elements"] == ["app.bst", "other"]
    assert report["records"][0]["derived_inputs"] == {"/env/CFLAGS": "/vars/flags"}
    assert "effective (define)" in render_groups(report)
    for entry in new.provenance["other"]["entries"]:
        entry["origin"]["file"] = "other.bst"
    assert len(analyze(old, new, grouped=True)["groups"]) == 2
    new.provenance = None
    assert len(analyze(old, new, grouped=True)["groups"]) == 2


def test_membership_changes_and_structural_inputs():
    old = graph({("app", "tool"): ["build"], ("tool", "lib"): ["run"]})
    new = copy.deepcopy(old)
    del new.edges["tool", "lib"]
    new.nodes["app"]["key"] = "b"
    report = analyze(old, new, grouped=True)
    groups = {g["evidence"]["kind"]: g for g in report["groups"]}
    assert groups["edge"]["evidence"]["from"] == "tool"
    assert groups["build_input"]["elements"] == ["app"]
    assert groups["build_input"]["evidence"]["element"] == "lib"
    del new.nodes["lib"]
    groups = {g["evidence"]["kind"]: g for g in analyze(old, new, grouped=True)["groups"]}
    assert groups["element"]["consumers"] == ["app"]
    assert "build_input" not in groups


def test_grouped_cli_is_opt_in_and_respects_check_fields(tmp_path, capsys):
    old, new = pair()
    args = []
    for graph_, path in ((old, tmp_path / "old.json"), (new, tmp_path / "new.json")):
        write_snapshot(graph_, path)
        args.append(str(path))
    assert explain_main([*args, "--format", "json"]) == 0
    assert "groups" not in json.loads(capsys.readouterr().out)
    args += ["--group-by", "cause", "--check"]
    assert explain_main([*args, "--format", "json"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["records"][0]["group_ids"] == [report["groups"][0]["id"]]
    assert explain_main(args) == 1
    assert "Candidate causes (1)" in capsys.readouterr().out
    assert explain_main([*args, "--fields", "key"]) == 0
    assert "Candidate causes (0)" in capsys.readouterr().out

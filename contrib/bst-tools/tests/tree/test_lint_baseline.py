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
import sys

import pytest
from .test_semantic import graph

from bst_tools.tree.lint import check, main, policy
from bst_tools.tree.model import write_snapshot
from bst_tools.tree.size import size_report


def config(tmp_path, rules):
    path = tmp_path / "policy.json"
    path.write_text(json.dumps({"version": 1, "rules": rules}))
    return path


def test_new_existing_resolved_with_changed_witnesses(tmp_path, capsys, monkeypatch):
    old = graph(
        {
            ("app", "middle"): ["run"],
            ("middle", "gcc"): ["run"],
            ("app", "removed"): ["run"],
            ("app", "tools"): ["build"],
            ("tools", "clang"): ["run"],
        }
    )
    new = graph(
        {
            ("app", "gcc"): ["run"],
            ("app", "tools"): ["run"],
            ("tools", "clang"): ["run"],
        }
    )
    policy_file = config(tmp_path, [{"id": "tools", "type": "runtime-tool", "match": ["gcc", "clang", "removed"]}])
    path = tmp_path / "current.json"
    write_snapshot(new, path)
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(old.as_dict())))
    args = ["--config", str(policy_file), "--snapshot", str(path)]
    assert main(args + ["--baseline", "-", "--format", "json"]) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["summary"] == {"error": 1, "warning": 0}
    assert result["baseline"]["new"] == 1
    assert [f["path"] for f in result["baseline"]["existing"]] == [["app", "gcc"]]
    assert [f["to"] for f in result["baseline"]["resolved"]] == ["removed"]
    assert result["findings"][0]["path"] == ["app", "tools", "clang"]
    assert result["findings"][0]["changed_edge"] == {
        "from": "app",
        "to": "tools",
        "previous_types": ["build"],
        "types": ["run"],
        "origin": None,
    }
    assert main(args + ["--baseline", str(path)]) == 0
    assert "0 new, 2 existing, 0 resolved" in capsys.readouterr().out
    assert main(args + ["--format", "json"]) == 1
    standalone = json.loads(capsys.readouterr().out)
    assert "baseline" not in standalone and "metrics" not in standalone
    assert standalone["summary"]["error"] == 2


def test_scope_and_root_are_part_of_identity_and_yaml_evidence(tmp_path):
    old = graph({("a", "pkg"): ["run"], ("b", "pkg"): ["build"]}, targets=["a", "b"])
    new = copy.deepcopy(old)
    new.edges["b", "pkg"] = frozenset(["run", "build"])
    origin = {"file": "b.bst", "line": 6, "column": 4}
    new.provenance = {"b": {"dependency_origins": {"pkg": origin}}}
    rules = policy(
        config(
            tmp_path,
            [
                {"id": "run", "type": "forbidden-dependency", "match": ["pkg"], "scope": "run"},
                {"id": "all", "type": "forbidden-dependency", "match": ["pkg"]},
            ],
        )
    )
    report = check(new, rules, baseline=old)
    assert [(f["target"], f["id"]) for f in report["findings"]] == [("b", "run")]
    assert report["findings"][0]["changed_edge"]["origin"] == origin
    assert len(report["baseline"]["existing"]) == 3
    assert not check(new, rules, targets=["a"], baseline=old)["failed"]


def test_redundant_roles_and_changed_alternative():
    old = graph({("app", "lib"): ["run", "build"], ("app", "x"): ["run"], ("x", "lib"): ["run"]})
    new = graph({("app", "lib"): ["run", "build"], ("app", "y"): ["build", "run"], ("y", "lib"): ["run"]})
    report = check(new, policy(), baseline=old)
    assert not report["failed"] and report["summary"] == {"error": 0, "warning": 1}
    assert [f["scope"] for f in report["findings"]] == ["build"]
    assert report["baseline"]["existing"][0]["path"] == ["app", "y", "lib"]
    assert check(new, policy(), fail_on="warning", baseline=old)["failed"]
    assert not check(new, policy(), fail_on="never", baseline=old)["failed"]


def test_cycles_detect_new_internal_edges_and_ignore_removed_ones():
    old = graph({("app", "a"): ["build"], ("a", "b"): ["run"], ("b", "a"): ["run"]})
    new = copy.deepcopy(old)
    new.edges["b", "b"] = frozenset(["run"])
    report = check(new, policy(), baseline=old)
    assert report["findings"][0]["path"] == ["b", "b"]
    assert not check(old, policy(), baseline=new)["failed"]
    del new.edges["b", "b"]
    del new.edges["b", "a"]
    assert len(check(new, policy(), baseline=old)["baseline"]["resolved"]) == 1


def test_random_cycle_regressions_match_independent_reachability(tmp_path):
    rng = random.Random(38)
    rules = policy(config(tmp_path, [{"id": "c", "type": "cycle"}]))

    def sample():
        names = "abcdef"
        g = graph({(a, b): ["run"] for a in names for b in names if rng.random() < 0.3}, targets=["a"])
        reach = {(n, n) for n in g.nodes} | set(g.edges)
        for k in names:
            reach.update((i, j) for i in names for j in names if (i, k) in reach and (k, j) in reach)
        return g, {(i, j) for i, j in g.edges if ("a", i) in reach and (j, i) in reach}

    for _ in range(100):
        old, before = sample()
        new, after = sample()
        report = check(new, rules, baseline=old)
        assert report["failed"] == bool(after - before)
        for f in report["findings"]:
            assert tuple(f["path"][:2]) in after - before
        json.dumps(report)


def examples(tmp_path):
    old = graph({("app", "lib"): ["run"]})
    new = graph({("app", "lib"): ["run"], ("app", "extra"): ["run", "build"], ("extra", "lib"): ["build", "run"]})
    for side, g in (("old", old), ("new", new)):
        write_snapshot(g, tmp_path / side)
        manifests = {
            name: {"file": {"type": "file", "size": size, "sha256": name}}
            for name, size in (("app", 50), ("lib", 50), ("extra", 12))
            if name in g.nodes
        }
        report = size_report(g.scoped("run"), manifests)
        (tmp_path / (side + ".du")).write_text(json.dumps(report))
    history = [{"element": n, "seconds": s} for n, s in (("app", 10), ("extra", 1), ("lib", 2))]
    (tmp_path / "history").write_text(json.dumps({"format_version": 1, "measurements": history}))
    return ["--baseline", str(tmp_path / "old"), "--snapshot", str(tmp_path / "new")]


def test_budgets_and_cli_exit_codes(tmp_path, capsys):
    args = examples(tmp_path)
    rules = [
        {"id": "runtime", "type": "runtime-growth", "max-increase": 1},
        {"id": "bytes", "type": "size-growth", "max-percent": 12},
        {"id": "time", "type": "critical-path-growth", "max-increase": 2.5, "severity": "warning"},
        {"id": "fanout", "type": "rebuild-growth", "match": ["lib"], "max-increase": 1},
        {"id": "skip", "type": "critical-path-growth", "targets": ["other"], "max-increase": 0},
    ]
    args += [
        "--config",
        str(config(tmp_path, rules)),
        "--baseline-size",
        str(tmp_path / "old.du"),
        "--size",
        str(tmp_path / "new.du"),
        "--build-history",
        str(tmp_path / "history"),
    ]
    assert main(args + ["--format", "json"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["summary"] == {"error": 1, "warning": 1}
    assert [f["id"] for f in report["findings"]] == ["fanout", "time"]
    metrics = {row["id"]: row for row in report["metrics"]}
    assert {k: (v["before"], v["after"]) for k, v in metrics.items()} == {
        "runtime": (1, 2),
        "bytes": (100, 112),
        "time": (10, 13),
        "fanout": (1, 3),
    }
    assert metrics["runtime"]["added"] == ["extra"]
    assert report["applied"]["skip"] == []
    assert main(args + ["--fail-on", "never"]) == 0
    text = capsys.readouterr().out
    assert "100 -> 112 bytes" in text and "1 -> 3 candidates" in text
    rules[1]["max-percent"] = 11.99
    config(tmp_path, rules)
    assert main(args + ["--format", "json"]) == 1
    assert json.loads(capsys.readouterr().out)["summary"]["error"] == 2


def test_new_runtime_member_even_at_constant_size_and_strict_zero_budget(tmp_path):
    old = graph({("app", "old"): ["run"]})
    new = graph({("app", "new"): ["run"]})
    rules = policy(
        config(
            tmp_path,
            [
                {"id": "any", "type": "forbidden-dependency", "match": ["*"], "scope": "run"},
                {"id": "count", "type": "runtime-growth", "max-percent": 0},
                {"id": "new", "type": "rebuild-growth", "match": ["*"], "exclude": ["old"], "max-percent": 200},
            ],
        )
    )
    report = check(new, rules, baseline=old)
    assert [(r["id"], r["to"]) for r in report["findings"]] == [("any", "new"), ("new", "new")]
    assert report["metrics"][0]["delta"] == 0
    assert report["metrics"][1]["before"] == 0
    assert not check(old, rules, baseline=old)["failed"]


@pytest.mark.parametrize("damage", [
    "incomplete", "wrong-scope", "key", "missing", "duplicate", "size", "zero", "errors", "missing-name",
    "skipped", "count", "unique", "paths", "total", "exclusive", "root", "closure",
])
def test_incomplete_or_stale_size_reports_cannot_pass(tmp_path, capsys, damage):
    args = examples(tmp_path)
    path = tmp_path / "new.du"
    data = json.loads(path.read_text())
    if damage == "incomplete":
        data["coverage"]["complete"] = False
    if damage == "wrong-scope":
        data["scope"] = "all"
    if damage == "key":
        data["elements"][0]["key"] = "stale"
    if damage == "missing":
        data["elements"].pop()
    if damage == "duplicate":
        data["elements"].append(data["elements"][0])
    if damage == "zero":
        data["elements"][0]["own"]["file_bytes"] = 0
    if damage == "errors":
        data["coverage"]["errors"] = [{"message": "checkout failed"}]
    if damage == "missing-name":
        data["coverage"]["missing"] = ["lib"]
    if damage == "skipped":
        data["coverage"]["skipped"] = ["app"]
    if damage == "count":
        del data["elements"][0]["own"]["known_file_bytes"]
    if damage == "unique":
        data["total"]["known_content_unique_bytes"] = 0
    if damage == "paths":
        data["total"]["regular_file_paths"] += 1
    if damage == "total":
        data["total"].update(file_bytes=200, known_file_bytes=200)
    if damage == "exclusive":
        data["roots"][0]["exclusive"]["missing"] = ["lib"]
    if damage == "root":
        data["roots"].append(data["roots"][0])
    if damage == "closure":
        data["elements"][0]["closure"]["known_file_bytes"] = 0
    if damage == "size":
        data["elements"][0]["own"]["file_bytes"] = False
    path.write_text(json.dumps(data))
    cfg = config(tmp_path, [{"id": "size", "type": "size-growth", "max-increase": 1}])
    args += ["--config", str(cfg), "--baseline-size", str(tmp_path / "old.du"), "--size", str(path)]
    assert main(args + ["--fail-on", "never"]) == 2
    assert "bst-du" in capsys.readouterr().err


@pytest.mark.parametrize("kind", ["critical-path-growth", "size-growth"])
def test_required_measurements_and_baseline(tmp_path, kind, capsys):
    pair = examples(tmp_path)
    cfg = config(tmp_path, [{"id": "limit", "type": kind, "max-increase": 0}])
    args = ["--config", str(cfg)]
    assert main(pair[2:] + args) == 2
    assert "--baseline" in capsys.readouterr().err
    assert main(pair + args) == 2
    assert kind in capsys.readouterr().err
    if kind == "critical-path-growth":
        (tmp_path / "history").write_text('{"format_version": 1, "measurements": []}')
        assert main(pair + args + ["--build-history", str(tmp_path / "history")]) == 2
        assert "missing build history" in capsys.readouterr().err
    else:
        assert main(pair + args + ["--size", str(tmp_path / "new.du")]) == 2


@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"max-increase": True},
        {"max-increase": -1},
        {"max-increase": 0.1},
        {"max-percent": "1"},
        {"max-increase": 3, "max-percent": 2},
        {"max-increase": 3, "scope": "all"},
    ],
)
def test_bad_budgets(tmp_path, fields):
    with pytest.raises(ValueError):
        policy(config(tmp_path, [{"id": "x", "type": "runtime-growth", **fields}]))


def test_bad_inputs_and_live_against_snapshot(tmp_path, monkeypatch, capsys):
    assert main(["--baseline", "-", "--snapshot", "-"]) == 2
    assert "stdin" in capsys.readouterr().err
    args = examples(tmp_path)
    assert main(args + ["--target", "extra"]) == 2
    assert "missing from baseline" in capsys.readouterr().err
    (tmp_path / "bad").write_text("{}")
    assert main(["--baseline", str(tmp_path / "bad"), "--snapshot", str(tmp_path / "old")]) == 2
    assert "snapshot" in capsys.readouterr().err

    def capture(targets, directory, options, **kwargs):
        assert targets == ["link"] and directory == "/project" and options == [["arch", "arm"]]
        return graph({("app", "lib"): ["run"], ("app", "gcc"): ["run"]})

    monkeypatch.setattr("bst_tools.tree.lint.capture", capture)
    cfg = config(tmp_path, [{"id": "x", "type": "runtime-tool", "match": ["*"]}])
    assert main(args[:2] + ["link", "-C", "/project", "-o", "arch", "arm", "--config", str(cfg)]) == 1
    out = capsys.readouterr().out
    assert "1 new, 1 existing" in out and "Changed edge: app -> gcc [run]" in out


def test_text_limit_does_not_hide_failures_or_truncate_json(tmp_path, capsys):
    old = graph({})
    new = graph({("app", str(i)): ["run"] for i in range(25)})
    before, after = tmp_path / "before", tmp_path / "after"
    write_snapshot(old, before)
    write_snapshot(new, after)
    cfg = config(
        tmp_path,
        [
            {"id": "tools", "type": "runtime-tool", "match": ["*"]},
            {"id": "added", "type": "runtime-growth", "max-increase": 2},
        ],
    )
    args = ["--config", str(cfg), "--baseline", str(before), "--snapshot", str(after)]
    assert main(args) == 1
    text = capsys.readouterr().out
    assert text.count("error [tools]") == 20 and "5 more rows" in text
    assert "26 errors" in text and "(+5 more)" in text
    assert main(args + ["--limit", "1"]) == 1
    assert "24 more rows" in capsys.readouterr().out
    assert main(args + ["--limit", "1", "--format", "json"]) == 1
    assert len(json.loads(capsys.readouterr().out)["findings"]) == 26

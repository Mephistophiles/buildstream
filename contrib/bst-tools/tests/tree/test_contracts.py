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
"""Run the installed CLI as an external consumer and check the published contracts."""

import json
import subprocess
import sys
import tarfile
from importlib.metadata import distribution
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from .test_headless import Inspector
from .test_input_diff import pair

from bst_tree import api
from bst_tools.tree.headless_inspection import main_artifact_files, main_inputs, main_source_files

FIXTURES = Path(__file__).parent / "contracts"
CASES = json.loads((FIXTURES / "cases.json").read_text())
INSPECTION = {
    "bst-inputs": main_inputs,
    "bst-source-files": main_source_files,
    "bst-artifact-files": main_artifact_files,
}


def check(command, report, version=1):
    assert type(report["format_version"]) is int and report["format_version"] == version
    Draft202012Validator(api.report_schema(command, version)).validate(report)


def run(argv, status, *, cwd=FIXTURES):
    completed = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=30)
    assert completed.returncode == status, completed.stderr
    report = json.loads(completed.stdout)
    check(argv[0], report)
    return report


def test_published_versions_and_entry_points():
    scripts = {e.name for e in distribution("bst-tools").entry_points if e.group == "console_scripts"}
    other = {"bst-cas", "bst-elf", "bst-diff", "bst-grep", "bst-blame", "bst-browse", "bst-review"}
    assert other <= scripts
    commands = scripts - other
    assert {case["argv"][0] for case in CASES} | INSPECTION.keys() == commands
    for command in commands:
        schema = api.report_schema(command)
        assert schema["$ref"] == f"#/$defs/{command}-v1"
    Draft202012Validator.check_schema(schema)
    schema["$defs"].clear()
    assert api.report_schema("bst-print")["$defs"]
    for command, version in (("bst-plan", 2), ("bst-browse", 1), ("bst-snapshot", True), ("bst-snapshot", 1.0)):
        with pytest.raises(ValueError):
            api.report_schema(command, version)


@pytest.mark.parametrize("case", CASES, ids=lambda row: row["argv"][0])
def test_external_consumer(case, tmp_path):
    cwd = FIXTURES
    if case["argv"][0] == "bst-sbom":
        cwd = tmp_path
        with tarfile.open(tmp_path / "image.tar", "w") as archive:
            archive.addfile(tarfile.TarInfo("usr/share/empty"))
    report = run(case["argv"], case["exit"], cwd=cwd)
    shorthand = list(case["argv"])
    if "--format" in shorthand:
        i = shorthand.index("--format")
        assert shorthand[i + 1] == "json"
        shorthand[i:i + 2] = ["--json"]
    else:
        shorthand.append("--json")
    assert run(shorthand, case["exit"], cwd=cwd) == report
    for pointer, expected in case["expect"].items():
        value = report
        for key in pointer.split("/")[1:]:
            key = key.replace("~1", "/").replace("~0", "~")
            value = value[int(key)] if isinstance(value, list) else value[key]
        assert value == expected, pointer


@pytest.mark.parametrize("command", INSPECTION)
def test_inspection_contract(command, monkeypatch, capsys):
    monkeypatch.setattr("bst_tools.tree.headless_inspection.ProjectInspector", Inspector)
    monkeypatch.setattr(Inspector, "source_root", None)
    assert INSPECTION[command](["app.bst", "--format", "json"]) == 0
    document = capsys.readouterr().out
    check(command, json.loads(document))
    assert INSPECTION[command](["app.bst", "--json"]) == 0
    assert capsys.readouterr().out == document


def test_external_report_pipeline(tmp_path):
    # Each file crosses a process boundary. The consumer never imports a CLI module.
    snapshot = str(FIXTURES / "after.json")
    log = str(FIXTURES / "build.log")
    history = run(["bst-build-history", log], 0, cwd=tmp_path)
    (tmp_path / "times.json").write_text(json.dumps(history))
    planned = run(
        ["bst-plan", "--snapshot", snapshot, "--build-history", "times.json", "--format", "json"], 0, cwd=tmp_path
    )
    assert planned["estimate"]["serial_seconds"] == 5
    (tmp_path / "plan.json").write_text(json.dumps(planned))
    observed = run(
        ["bst-plan", "--from-plan", "plan.json", "--actual", log, "--check", "--format", "json"], 0, cwd=tmp_path
    )
    assert observed["actual"]["consistent"] is True
    for version in (True, 1.0, 2):
        (tmp_path / "plan.json").write_text(json.dumps(dict(planned, format_version=version)))
        result = subprocess.run(
            ["bst-plan", "--from-plan", "plan.json", "--actual", log, "--format", "json"],
            cwd=tmp_path,
            capture_output=True,
            timeout=30,
        )
        assert result.returncode == 2 and result.stderr and not result.stdout


def test_schema_rejects_drift_but_permits_additions():
    report = api.plan(api.read_snapshot(FIXTURES / "after.json"), history=api.read_history(FIXTURES / "history.json"))
    schema = Draft202012Validator(api.report_schema("bst-plan"))
    schema.validate(dict(report, extra_evidence={}))
    for change in (
        {"format_version": True},
        {"format_version": 2},
        {"query": "other"},
        {"complete": 1},
        {"estimate": dict(report["estimate"], serial_seconds="unknown")},
    ):
        assert not schema.is_valid(dict(report, **change))
    del report["estimate"]["serial_seconds"]
    assert not schema.is_valid(report)
    assert not Draft202012Validator(api.report_schema("bst-lint")).is_valid(report)


def test_snapshot_versions(tmp_path):
    graph = pair()[1]
    for version in (3, 2, 1):
        raw = graph.as_dict()
        check("bst-snapshot", raw, version)
        for other in {1, 2, 3} - {version}:
            assert not Draft202012Validator(api.report_schema("bst-snapshot", other)).is_valid(raw)
        for suffix in ("json", "json.gz", "bstsnap"):
            path = tmp_path / f"input.{suffix}"
            api.write_snapshot(graph, path)
            assert api.read_snapshot(path).as_dict() == raw
        if version == 3:
            graph.provenance = None
        else:
            graph.details = None


def test_public_api_from_an_independent_process(tmp_path):
    code = """
import json
import sys
from bst_tree import api

from bst_tools.tree import api as current
assert api.API_VERSION == 1 and api.__all__ == current.__all__
assert all(getattr(api, name) is getattr(current, name) for name in api.__all__)
assert not {"jsonschema", "textual", "buildstream", "bst_tools.cas"} & sys.modules.keys()
before, after = map(api.read_snapshot, sys.argv[1:])
assert api.has_changes(api.compare(before, after))
assert api.has_semantic_changes(api.SemanticDiff(before, after).report())
assert api.has_impact(api.compare_impact(before, after))
assert api.explain_keys(before, after)["records"]
assert api.explain_why(after, "lib.bst")["targets"][0]["reachable"]
assert api.lint(after, api.policy(), baseline=before)["baseline"]["new"] == 1
assert api.optimize(after, suggest=True)["suggestions"]["total"] == 1
edited = api.simulate(after, remove_edges=[("app.bst", "lib.bst")])
assert edited.cache_state is None and after.cache_state
print(json.dumps(api.query_graph(edited, "path", source="app.bst", element="lib.bst")))
"""
    result = subprocess.check_output(
        [sys.executable, "-c", code, FIXTURES / "before.json", FIXTURES / "after.json"],
        cwd=tmp_path,
        text=True,
        timeout=30,
    )
    path = json.loads(result)
    check("bst-path", path)
    assert path["paths"][0]["nodes"] == ["app.bst", "tool.bst", "lib.bst"]


def test_cli_reports_equal_the_public_headless_api():
    graph = api.read_snapshot(FIXTURES / "after.json")
    baseline = api.read_snapshot(FIXTURES / "before.json")
    flags = ["--snapshot", "after.json", "--format", "json"]
    cases = [
        (["bst-print", "--scope", "build"], api.query_graph(graph, "tree", scope="build")),
        (["bst-why", "lib.bst"], api.explain_why(graph, "lib.bst")),
        (["bst-optimize", "--suggest"], api.optimize(graph, suggest=True)),
        (["bst-lint", "--baseline", "before.json"], api.lint(graph, api.policy(), baseline=baseline)),
    ]
    for argv, report in cases:
        assert run(argv + flags, int(report.get("failed", False))) == json.loads(json.dumps(report))


def test_reject_unsupported_graph_queries():
    graph = api.read_snapshot(FIXTURES / "after.json")
    for command in ("oops", "rdeps", "paths"):
        with pytest.raises(ValueError):
            api.query_graph(graph, command)
    with pytest.raises(ValueError):
        api.query_graph(graph, "chains", source="app.bst", element="lib.bst", max_chains=0)


def test_size_budget_consumer(tmp_path):
    import io
    import tarfile

    # A shared archive is counted once per element in logical bytes.
    with tarfile.open(tmp_path / "files.tar", "w") as tar:
        entry = tarfile.TarInfo("file")
        entry.size = 3
        tar.addfile(entry, io.BytesIO(b"abc"))
    sizes = []
    for side in ("before", "after"):
        args = ["bst-du", "--snapshot", str(FIXTURES / f"{side}.json"), "--format", "json", "--check-max", "3"]
        for name in ("app.bst", "lib.bst"):
            args += ["--archive", name, "files.tar"]
        report = run(args, int(side == "after"), cwd=tmp_path)
        assert report["coverage"]["complete"]
        path = tmp_path / f"{side}-size.json"
        path.write_text(json.dumps(report))
        sizes.append(api.read_sizes(path))

    old, new = [api.read_snapshot(FIXTURES / f"{side}.json") for side in ("before", "after")]
    config = tmp_path / "policy.yml"
    config.write_text("version: 1\nrules:\n- {id: bytes, type: size-growth, max-increase: 0}\n")
    result = api.lint(new, api.policy(config), baseline=old, sizes=sizes)
    check("bst-lint", result)
    assert result["failed"] and result["metrics"][0]["delta"] == 3
    with pytest.raises(ValueError):
        api.lint(new, api.policy(), fail_on="typo")


def test_public_imports_and_schema_registry():
    expected = {
        "API_VERSION",
        "Graph",
        "SemanticDiff",
        "analyze_runs",
        "audit",
        "capture",
        "compare",
        "compare_impact",
        "consumers",
        "estimate",
        "explain_keys",
        "explain_why",
        "has_changes",
        "has_impact",
        "has_semantic_changes",
        "lint",
        "optimize",
        "plan",
        "policy",
        "query_graph",
        "read_history",
        "read_sizes",
        "read_snapshot",
        "removal_impact",
        "report_schema",
        "simulate",
        "trends",
        "write_snapshot",
    }
    assert expected <= set(api.__all__) <= vars(api).keys()
    graph = api.read_snapshot(FIXTURES / "after.json")
    check("bst-impact", api.consumers(graph, "lib.bst"))
    check("bst-impact", api.removal_impact(graph, remove=["lib.bst"]))
    check("bst-optimize", api.optimize(graph, suggest_build="app.bst"))
    check("bst-optimize", api.trends([FIXTURES / "before.json", FIXTURES / "after.json"], remove=["lib.bst"]))

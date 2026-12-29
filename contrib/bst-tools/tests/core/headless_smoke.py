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
"""Run in a fresh environment with only the base wheel installed."""

from importlib.metadata import distribution
from importlib.util import find_spec
import io
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile

for optional in ("textual", "rich", "elftools", "buildstream"):
    assert find_spec(optional) is None, f"Unexpected optional package {optional}"

from bst_tools.cas.batch import batches
from bst_tools.cas.digest import digest_parts
from bst_tools.tree.review_analysis import compare_plans

assert list(batches(["app.bst"])) == [["app.bst"]]
assert digest_parts("a" * 64 + "/0") == ("a" * 64, 0)
assert "bst_tools.cas.index" not in sys.modules

from bst_tools.diff.cli import main as artifact_diff
from bst_tree.api import API_VERSION, Graph, read_snapshot, report_schema, validate_stream, write_snapshot

assert API_VERSION == 1
assert report_schema("bst-snapshot", 3)["$ref"] == "#/$defs/bst-snapshot-v3"
assert report_schema("bst-cas", mode="find", framing="jsonl")["x-stream"]["terminal"] == "summary"
assert report_schema("bst-elf")["x-contract"]["mode"] == "elf-dependencies"
assert "jsonschema" not in sys.modules

scripts = {ep.name for ep in distribution("bst-tools").entry_points if ep.group == "console_scripts"}
assert len(scripts) == 33 and "bst-tree" not in scripts
assert not (Path(sys.executable).parent / "bst-tree").exists()

for removed in ("bst_tools.tree.cli", "bst_tools.tree.artifacts", "bst_tools.tree.artifact_cli", "bst_tools.tree.artifact_tui", "bst_tools.tree.artifact_process"):
    assert find_spec(removed) is None, f"Removed module leaked into the wheel: {removed}"


def run_tool(name, *args, input=None):
    executable = Path(sys.executable).parent / name
    return subprocess.run([executable, *args], input=input, text=True, capture_output=True)


for command in sorted(scripts):
    help_result = run_tool(command, "--help")
    assert help_result.returncode == 0, (command, help_result.stderr)
    assert "Examples\n" in help_result.stdout and f"\n  {command} " in help_result.stdout, command
    version_result = run_tool(command, "--version")
    assert version_result.returncode == 0, (command, version_result.stderr)
    assert version_result.stdout.strip() == f"{command} {distribution('bst-tools').version}", command
    if command not in ("bst-browse", "bst-review"):
        assert "--json" in help_result.stdout and "--format" in help_result.stdout, command
    if "--option " in help_result.stdout and command not in ("bst-snapshot", "bst-trace"):
        assert "-o " in help_result.stdout or "-o," in help_result.stdout, command

for argv, extra in [
    (["bst-cas", "stats", "--json"], "cas"),
    (["bst-elf", "--archive", "image.bst", "image.tar", "--json"], "elf"),
]:
    result = run_tool(*argv)
    assert result.returncode == 2, result
    assert f"bst-tools[{extra}]" in json.loads(result.stdout)["error"], result

with tempfile.TemporaryDirectory() as temporary:
    root = Path(temporary)
    trace = Path(__file__).resolve().parents[1] / "tree/contracts/trace.jsonl"
    doctor = run_tool("bst-doctor", "--trace", str(trace), "--json")
    assert doctor.returncode == 0, doctor.stderr
    diagnosis = json.loads(doctor.stdout)
    assert diagnosis["journal"]["attempts"] == 1
    assert any(item["id"] == "trace.adapter" and item["status"] == "blocked" for item in diagnosis["checks"])
    observed = run_tool("bst-trace", "--replay", "-", "--format", "json", input=trace.read_text())
    assert observed.returncode == 0, observed.stderr
    assert json.loads(observed.stdout)["attempts"][0]["inputs"][0]["provider"] == "lib.bst"
    usage = run_tool("bst-usage", "-", "--format", "json", input=trace.read_text())
    assert usage.returncode == 0, usage.stderr
    assert json.loads(usage.stdout)["attempts"][0]["dependencies"][0]["status"] == "observed"
    archives = []
    for name in ("before", "after"):
        path = root / (name + ".tar")
        data = (name + "\n").encode()
        with tarfile.open(path, "w") as archive:
            member = tarfile.TarInfo("config")
            member.size = len(data)
            archive.addfile(member, io.BytesIO(data))
        archives.append(str(path))
    owners = run_tool("bst-blame", "--archive", "a", archives[0], "--archive", "b", archives[1], "--diff", "--json", "config")
    assert owners.returncode == 0, owners
    assert json.loads(owners.stdout.splitlines()[0])["content_comparison"] == "different"
    legacy = run_tool("bst-cas", "--json", "blame", "--archive", "a", archives[0], "--archive", "b", archives[1], "--diff", "config")
    summary = validate_stream("bst-cas", io.BytesIO(legacy.stdout.encode()), mode="blame")
    assert summary["matched_paths"] == 1 and summary["coverage"]["complete"]
    assert (legacy.returncode, legacy.stdout, legacy.stderr) == (0, owners.stdout, owners.stderr)
    inventory = run_tool("bst-sbom", "--image", archives[0], "--format", "json")
    assert inventory.returncode == 0, inventory.stderr
    assert json.loads(inventory.stdout)["files"][0]["path"] == "/config"
    spec, bundle = root / "producer.json", root / "portable"
    spec.write_text(json.dumps({
        "format_version": 1, "release": "demo",
        "builds": [{"id": "job", "producer": "make", "repository": "sdk/demo", "source": ".",
                    "source_state": "unknown", "revision": None, "architecture": "arm64",
                    "configuration": "debug", "run": "ci-1", "attempt": 1}],
        "outputs": [{"id": "base", "build": "job", "slot": "image"}],
    }))
    published = run_tool("bst-sbom", "--export-release", str(spec), str(bundle), "--artifact", "base", archives[0], "--json")
    assert published.returncode == 0, published.stderr
    verified = run_tool("bst-sbom", "--validate-release", str(bundle), "--json")
    assert verified.returncode == 0 and verified.stdout == published.stdout, verified
    assert json.loads(verified.stdout)["query"] == "sbom-release"
    nested = run_tool("bst-sbom", "--containment", str(bundle), "--contents-of", "base",
                      "--scan-nested", "--artifact", "base", archives[0], "--json")
    assert nested.returncode == 0, nested.stderr
    assert json.loads(nested.stdout)["result"] == "no-match-in-scope"
    pins = run_tool("bst-sbom", "--make-scope", "--bundle", "demo", str(bundle))
    assert pins.returncode == 0, pins.stderr
    scope = root / "scope.json"
    scope.write_text(pins.stdout)
    consumers = run_tool("bst-sbom", "--release-scope", str(scope), "--bundle", "demo", str(bundle),
                         "--output", "demo:base", "--json")
    assert consumers.returncode == 0, consumers.stderr
    assert json.loads(consumers.stdout)["result"] == "unknown"
    for hits in (0, 1):
        indexed = run_tool("bst-sbom", "--release-scope", str(scope), "--bundle", "demo", str(bundle),
                           "--output", "demo:base", "--json", "--index", str(root / "sbom.db"), "--index-stats")
        assert indexed.returncode == 0 and indexed.stdout == consumers.stdout, indexed
        assert json.loads(indexed.stderr)["reused"] == hits
    # Compare delivered bytes after discarding the original archives. No CAS database or optional extras.
    outer = root / "outer.tar"
    payload = root / "payload.tar"
    payload.write_bytes(Path(archives[0]).read_bytes())
    with tarfile.open(outer, "w") as archive:
        archive.add(payload, arcname="vendor/base.tar")
    clean = json.loads(spec.read_text())
    clean["builds"][0].update(source_state="clean", revision="a" * 40)
    clean["outputs"].append({"id": "product", "build": "job", "slot": "product"})
    spec.write_text(json.dumps(clean))
    saved = root / "saved"
    exported = run_tool("bst-sbom", "--export-release", str(spec), str(saved),
                        "--artifact", "base", str(payload), "--artifact", "product", str(outer))
    assert exported.returncode == 0, exported.stderr
    outer.unlink()
    payload.unlink()
    frozen = run_tool("bst-sbom", "--make-scope", "--bundle", "demo", str(saved))
    assert frozen.returncode == 0, frozen.stderr
    scope.write_text(frozen.stdout)
    compared = run_tool("bst-sbom", "--compare-releases", str(scope), str(scope),
                        "--before-bundle", "demo", str(saved), "--after-bundle", "demo", str(saved),
                        "--output", "demo:base", "--require-complete", "--json")
    assert compared.returncode == 0, compared.stderr
    change, = json.loads(compared.stdout)["changes"]
    assert change["changes"] == ["unchanged"] and change["after"]["file"] == "/vendor/base.tar"
    # Exercise export, direct and indexed replay, and all three CI outcomes
    # with the same three-repository fixture used by the interactive review.
    subprocess.run([sys.executable, Path(__file__).with_name("release_workflow.py")], check=True)
    direct = run_tool("bst-sbom", "--image", archives[0], "--analyze-elf")
    assert direct.returncode == 2 and "bst-tools[elf]" in direct.stderr, direct
    assert artifact_diff([*archives, "--archives", "--format", "json", "--check"]) == 1
    assert artifact_diff([archives[0], archives[0], "--archives", "--check"]) == 0
    graph = Graph(
        ["app.bst"], {"app.bst": {"kind": "import", "key": None, "source_info": None, "workspace": False}}, {}, {}
    )
    plans, observed = compare_plans((graph, graph), None, {"cold": True}, None)
    assert observed is None and plans[0] == plans[1] and plans[0]["build"] == ["app.bst"]
    snapshot = root / "graph.json"
    write_snapshot(graph, snapshot)
    assert run_tool("bst-print", "--snapshot", str(snapshot), "--format", "json").returncode == 0
    assert run_tool("bst-graph-diff", str(snapshot), str(snapshot), "--check").returncode == 0
    app, library = "app.bst", "lib.bst"
    graph.nodes[library] = dict(graph.nodes[app])
    graph.edges[app, library] = frozenset({"run"})
    write_snapshot(graph, snapshot)
    graph.edges[app, library] = frozenset({"build"})
    updated = root / "updated.json"
    write_snapshot(graph, updated)
    packed = root / "updated.bstsnap"
    convert = run_tool("bst-snapshot", "--from-snapshot", str(updated), "-o", str(packed))
    assert convert.returncode == 0, convert.stderr
    assert read_snapshot(packed).as_dict() == graph.as_dict()
    query = str(root / "paths.json")
    saved = run_tool("bst-paths", library, "--snapshot", str(snapshot), "--scope", "run", "--save-query", query, "--json")
    assert saved.returncode == 0 and json.loads(saved.stdout)["paths"][0]["nodes"] == [app, library], saved
    replay = run_tool("bst-paths", "--snapshot", str(packed), "--replay-query", query, "--json")
    assert replay.returncode == 0 and json.loads(replay.stdout)["paths"] == [], replay
    equivalent = run_tool("bst-graph-diff", str(packed), str(updated), "--check")
    assert equivalent.returncode == 0, equivalent.stderr

    graph_delta = run_tool(
        "bst-graph-diff", str(snapshot), "-", "--format", "json", "--check", input=updated.read_text()
    )
    assert graph_delta.returncode == 1, graph_delta.stderr
    assert json.loads(graph_delta.stdout)["edges"][0]["new"] == ["build"]

    closure_delta = run_tool(
        "bst-closure-diff", str(snapshot), str(updated), "--scope", "run", "--format", "json", "--check"
    )
    assert closure_delta.returncode == 1, closure_delta.stderr
    assert json.loads(closure_delta.stdout)["targets"][0]["changes"] == [
        {"name": library, "change": "removed", "old": ["run"], "new": []}
    ]

    impact = run_tool(
        "bst-impact", app, "--snapshot", "-", "--remove-edge", app, library,
        "--scope", "run", "--format", "json", "--check", input=snapshot.read_text()
    )
    assert impact.returncode == 1, impact.stderr
    assert json.loads(impact.stdout)["targets"][0]["scopes"]["run"]["removed"] == [library]

    explanation = run_tool("bst-key-explain", str(snapshot), str(updated), "--format", "json")
    assert explanation.returncode == 0, explanation.stderr
    assert json.loads(explanation.stdout)["records"][0]["evidence"] == ["dependencies"]

    printed = run_tool("bst-print", "--snapshot", "-", "--format", "json", input=snapshot.read_text())
    assert printed.returncode == 0, printed.stderr
    assert json.loads(printed.stdout)["graph"] == json.loads(snapshot.read_text())
    browse = run_tool("bst-browse", "--help")
    assert browse.returncode == 0 and "bst-browse" in browse.stdout, browse.stderr

    review = run_tool("bst-review", "--help")
    assert review.returncode == 0 and "bst-review" in review.stdout, review.stderr
    policy = root / "lint.yml"
    policy.write_text("version: 1\nrules: [{id: block, type: runtime-tool, match: [lib.bst]}]\n")
    lint = run_tool("bst-lint", "--config", str(policy), "--snapshot", "-", "--format", "json", input=snapshot.read_text())
    assert lint.returncode == 1, lint.stderr
    assert json.loads(lint.stdout)["findings"][0]["path"] == [app, library]
    assert run_tool("bst-lint", "--config", str(policy), "--snapshot", str(updated)).returncode == 0

    compare = ["--config", str(policy), "--snapshot", str(snapshot), "--format", "json", "--baseline"]
    retained = run_tool("bst-lint", *compare, str(snapshot))
    assert retained.returncode == 0, retained.stderr
    assert len(json.loads(retained.stdout)["baseline"]["existing"]) == 1
    added = run_tool("bst-lint", *compare, "-", input=updated.read_text())
    assert added.returncode == 1, added.stderr
    assert json.loads(added.stdout)["findings"][0]["changed_edge"]["previous_types"] == ["build"]

    why = run_tool("bst-why", app, library, "--snapshot", str(snapshot), "--scope", "run", "--format", "json")
    assert why.returncode == 0, why.stderr
    assert json.loads(why.stdout)["targets"][0]["scopes"]["run"]["path"] == [app, library]

    grouped = run_tool("bst-key-explain", str(snapshot), str(updated), "--group-by", "cause", "--format", "json")
    assert grouped.returncode == 0, grouped.stderr
    assert json.loads(grouped.stdout)["groups"][0]["evidence"]["kind"] == "edge"

    chains = run_tool("bst-chains", app, library, "--snapshot", "-", input=updated.read_text())
    assert chains.returncode == 0, chains.stderr
    assert chains.stdout == f"{app} -> {library}\n"

    rebuild = run_tool("bst-rebuild-select", app, library, "--snapshot", str(updated))
    assert rebuild.returncode == 0, rebuild.stderr
    assert rebuild.stdout == f"{library} {app}\n"

    history = root / "history.json"
    collect = run_tool(
        "bst-build-history", "-", "-o", str(history),
        input=f"[00:00:12][abcdef01][   build:{library}   ] SUCCESS project/lib/abcdef01-build.20260601-123456.log\n",
    )
    assert collect.returncode == 0, collect.stderr
    timed = run_tool(
        "bst-rebuild-select", app, library, "--snapshot", str(updated), "--build-history", str(history), "--format", "json"
    )
    assert timed.returncode == 0, timed.stderr
    estimate = json.loads(timed.stdout)["estimate"]
    assert estimate["known_seconds"] == 12 and estimate["missing"] == [app] and estimate["serial_seconds"] is None

    observed = json.loads(updated.read_text())
    observed["cache_state"] = {app: "cached", library: "buildable"}
    warm = run_tool("bst-plan", "--snapshot", "-", "--check", "--format", "json", input=json.dumps(observed))
    assert warm.returncode == 0, warm.stderr
    assert json.loads(warm.stdout)["cached"] == [app]
    cold = run_tool("bst-plan", "--snapshot", str(updated), "--cold", "--check", "--format", "json")
    assert cold.returncode == 1, cold.stderr
    assert json.loads(cold.stdout)["build"] == [library, app]

    saved = root / "plan.json"
    saved.write_text(cold.stdout)
    audit = run_tool(
        "bst-plan", "--from-plan", str(saved), "--actual", "-", "--check", "--format", "json",
        input=(
            "[--:--:--][        ][    main:core activity ] START   Build\n"
            f"[00:00:02][abcdef01][    pull:{library} ] SUCCESS demo/abcdef01-pull.20261201-080000.log\n"
            f"[00:00:03][abcdef02][   build:{app} ] SUCCESS demo/abcdef02-build.20261201-080002.log\n"
            "[00:00:05][        ][    main:core activity ] SUCCESS Build\n"
        ),
    )
    assert audit.returncode == 1, audit.stderr
    actual = json.loads(audit.stdout)["actual"]
    assert actual["pulled"] == [library] and actual["matched"] == [app] and not actual["skipped"]

    optimized = run_tool(
        "bst-optimize", "--snapshot", "-", "--build-history", str(history), "--explain", library,
        "--remove-edge", app, library, "--format", "json", input=updated.read_text()
    )
    assert optimized.returncode == 0, optimized.stderr
    result = json.loads(optimized.stdout)
    assert result["scenario"]["avoided"]["serial_seconds"] == 12
    assert result["explanation"]["elements"] == sorted([app, library])
    assert result["explanation"]["serial_seconds"] is None

    graph.metadata["strict"] = True
    for path, key in ((snapshot, "a"), (updated, "b")):
        for node in graph.nodes.values():
            node["key"] = key * 64
        write_snapshot(graph, path)
    series = run_tool(
        "bst-optimize", "--series", str(snapshot), str(updated), "--explain", library,
        "--build-history", str(history), "--format", "json"
    )
    assert series.returncode == 0, series.stderr
    result = json.loads(series.stdout)
    assert result["rebuilds"][0]["known_seconds"] == 12
    assert result["intervals"][0]["explanation"]["elements"] == sorted([app, library])

    profile = run_tool(
        "bst-plan", "--run", str(updated), "-", "--cold", "--format", "json", "--check",
        input=(
            "[--:--:--][        ][    main:core activity ] START   Build\n"
            f"[00:00:07][bbbbbbbb][   build:{library} ] SUCCESS demo/bbbbbbbb-build.20261201-080000.log\n"
            f"[00:00:03][bbbbbbbb][   build:{app} ] SUCCESS demo/bbbbbbbb-build.20261201-080007.log\n"
            "[00:00:11][        ][    main:core activity ] SUCCESS Build\n"
        ),
    )
    assert profile.returncode == 0, profile.stderr
    timed = json.loads(profile.stdout)["runs"][0]
    assert timed["observed"]["seconds"] == 10 and timed["observed"]["path"] == [library, app]
    assert timed["timeline"] is None

    repeated = run_tool(
        "bst-cache-audit", "--run", str(updated), "-", "--format", "json", "--check",
        input=(
            "[--:--:--][        ][    main:core activity ] START   Build\n"
            + f"[00:00:07][bbbbbbbb][   build:{library} ] SUCCESS demo/bbbbbbbb-build.20261201-080000.log\n" * 2
            + "[00:00:14][        ][    main:core activity ] SUCCESS Build\n"
        ),
    )
    assert repeated.returncode == 1, repeated.stderr
    assert json.loads(repeated.stdout)["summary"]["prefix_repeat_seconds"] == 7

    size = run_tool("bst-du", "--archive", app, archives[0], "--format", "json")
    assert size.returncode == 0, size.stderr
    assert json.loads(size.stdout)["total"]["file_bytes"] == len(b"before\n")
assert not any(name == "textual" or name.startswith("textual.") for name in sys.modules)

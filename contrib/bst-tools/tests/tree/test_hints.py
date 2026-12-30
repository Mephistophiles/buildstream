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
"""Follow suggested commands as a user would, without building any project."""

import json
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from . import test_sbom
from .test_contracts import check

from bst_tools.tree import sbom_cli, snapshot, trace_cli, usage_cli
from bst_tools.tree.trace import encode

evidence = test_sbom.evidence
DATA = Path(__file__).parent / "contracts"


def commands(output):
    return [shlex.split(line) for line in output.splitlines() if line.startswith("    bst")]


def test_follow_journal_to_impact(tmp_path, capsys):
    path = tmp_path / "run 'name' $(echo private).jsonl"
    path.write_bytes((DATA / "usage-tool.jsonl").read_bytes())
    graph = str(DATA / "usage-graph.json")
    assert trace_cli.main(["--replay", str(path), "--snapshot", graph, "--hints", "always", "--json"]) == 0
    result = capsys.readouterr()
    assert json.loads(result.out)["exit_code"] == 0
    usage, detail = commands(result.err)
    assert usage == ["bst-usage", str(path), "--snapshot", graph]
    assert detail[0] == "bst-trace" and "--element=app.bst" in detail
    assert trace_cli.main(detail[1:]) == 0
    assert json.loads(capsys.readouterr().out)["attempts"][0]["element"] == "app.bst"
    assert usage_cli.main([*usage[1:], "--hints", "always"]) == 0
    replay, impact = commands(capsys.readouterr().err)
    assert replay == ["bst-trace", "--replay", str(path)]
    assert impact[0] == "bst-impact"
    result = subprocess.run([*impact, "--json"], capture_output=True, text=True, check=True, timeout=15)
    assert json.loads(result.stdout)["usage"]["eligible"] == ["lib.bst"]


def test_terminal_defaults_and_opt_out(monkeypatch, capsys):
    args = ["--replay", str(DATA / "trace.jsonl")]
    assert trace_cli.main(args) == 0
    plain = capsys.readouterr()
    assert not plain.err
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
    assert trace_cli.main(args) == 0
    auto = capsys.readouterr()
    assert auto.out == plain.out and "bst-usage" in auto.err
    assert trace_cli.main([*args, "--hints", "never"]) == 0
    assert capsys.readouterr() == plain
    assert trace_cli.main([*args, "--json"]) == 0
    assert not capsys.readouterr().err
    assert trace_cli.main([*args, "--error-lines", "30"]) == 2


def test_startup_failure_points_to_recorder(monkeypatch, tmp_path, capfd):
    path = tmp_path / "failed.jsonl"
    project = str(tmp_path / "a project")
    target = "toolchain.bst:llvm/runtimes.bst"
    monkeypatch.setattr(trace_cli, "version", lambda _: trace_cli.LIVE_BST_VERSION)
    monkeypatch.setattr(trace_cli, "project_name", lambda _: "demo")
    monkeypatch.setattr(trace_cli, "plugin_digest", lambda: "a" * 64)
    monkeypatch.setattr(sys, "platform", "linux")
    popen = subprocess.Popen

    def startup_error(argv, **kwargs):
        worker = "import sys; print('original plugin error', file=sys.stderr); sys.exit(255)"
        return popen([sys.executable, "-I", "-c", worker], **kwargs)

    monkeypatch.setattr(subprocess, "Popen", startup_error)
    options = ["--hints", "always", "--json"]
    assert trace_cli.main(["-o", str(path), *options, "-C", project, "--option", "token", "PRIVATE", target]) == 255
    result = capfd.readouterr()
    assert json.loads(result.out)["attempts"] == []
    assert "original plugin error" in result.err and sys.executable in result.err
    assert "PRIVATE" not in result.err
    assert commands(result.err) == [
        ["bst-doctor", "-C", project, "--probe-project", target, "--check"],
        ["bst-trace", "--replay", str(path), "--json"],
    ]
    for private in ("PRIVATE", "original plugin error", project, sys.executable):
        assert private not in path.read_text()
    assert trace_cli.main(["--replay", str(path), *options]) == 0
    replay = capfd.readouterr()
    assert commands(replay.err) == [["bst-doctor", "--probe-project", target, "--check"]]
    assert sys.executable not in replay.err


def test_new_recording_and_build_failure(monkeypatch, tmp_path, capsys):
    path = tmp_path / "failed.jsonl"
    project = str(tmp_path / "a project")

    def record(args):
        argv = trace_cli.build_command(args)
        assert argv[argv.index("--error-lines") + 1] == "80"
        assert "--retry-failed" in argv and "PRIVATE" in argv
        return {
            "exit_code": 17,
            "attempts": [
                {
                    "element": "docs.bst",
                    "status": "failed",
                    "gaps": ["sandbox-command-failed"],
                    "actions": [{"mode": "syscalls"}],
                }
            ],
        }

    monkeypatch.setattr(trace_cli, "record", record)
    assert (
        trace_cli.main(
            [
                "-o",
                str(path),
                "--hints",
                "always",
                "--json",
                "-C",
                project,
                "--retry-failed",
                "--option",
                "token",
                "PRIVATE",
                "--error-lines",
                "80",
                "image.bst",
            ]
        )
        == 17
    )
    result = capsys.readouterr()
    assert json.loads(result.out)["exit_code"] == 17
    assert "PRIVATE" not in result.err and "sandbox command failed" in result.err and "strace was active" in result.err
    log, inputs, replay = commands(result.err)
    assert log == ["bst", "--strict", "-C", project, "artifact", "log", "--", "docs.bst"]
    assert inputs == ["bst-inputs", "-C", project, "--", "docs.bst"]
    assert replay == ["bst-trace", "--replay", str(path), "--element=docs.bst", "--json"]


@pytest.mark.parametrize(
    "reason,expected",
    [
        ("cached-failure", "reused a failed artifact"),
        ("missing-command", "missing in the sandbox"),
        ("sandbox-command-failed", "sandbox command failed"),
    ],
)
def test_failure_replay(tmp_path, capsys, reason, expected):
    trace = tmp_path / "docs.jsonl"
    rows = [json.loads(line) for line in (DATA / "trace.jsonl").read_bytes().splitlines()]
    rows[1]["element"] = "docs.bst"
    rows[-3]["status"] = "failed"
    rows[-1]["exit_code"] = 1
    trace.write_bytes(b"".join(map(encode, [*rows[:2], {"attempt": 1, "kind": "gap", "reason": reason}, *rows[-3:]])))
    assert trace_cli.main(["--replay", str(trace), "--hints", "always"]) == 0
    result = capsys.readouterr()
    assert expected in result.err and "bst-usage" not in result.err
    assert "Build exit 1" in result.out


def test_snapshot_hints_are_runnable(tmp_path, capsys):
    path = tmp_path / "a graph.bstsnap"
    assert snapshot.main(["--from-snapshot", str(DATA / "after.json"), "-o", str(path), "--hints", "always"]) == 0
    steps = commands(capsys.readouterr().err)
    assert [step[0] for step in steps] == ["bst-print", "bst-plan", "bst-why"]
    for step in steps:
        subprocess.run(step, capture_output=True, check=True, timeout=15)


def test_no_stale_stdin_replay():
    p = subprocess.run(
        ["bst-trace", "--replay", "-", "--hints", "always"],
        input=(DATA / "trace.jsonl").read_text(),
        capture_output=True,
        check=True,
        text=True,
        timeout=15,
    )
    assert "Save the original" in p.stderr and not commands(p.stderr)


def test_cache_hits_and_event_loss_do_not_suggest_removals(tmp_path, capsys):
    rows = [json.loads(line) for line in (DATA / "trace.jsonl").read_bytes().splitlines()]
    path = tmp_path / "cache.jsonl"
    rows[1]["status"] = "cached"
    for dropped, message in [(0, "No fresh build"), (5, "Events were lost")]:
        rows[-2]["dropped"] = dropped
        path.write_bytes(b"".join(map(encode, [*rows[:2], *rows[-2:]])))
        assert trace_cli.main(["--replay", str(path), "--hints", "always"]) == 0
        result = capsys.readouterr()
        assert message in result.err and "--only-unobserved" not in result.err
        assert usage_cli.main([str(path), "--snapshot", str(DATA / "after.json"), "--hints", "always"]) == 0
        assert "bst-impact" not in capsys.readouterr().err


@pytest.mark.parametrize(
    "mode,message",
    [
        ("hooks", "Hooks record staging only"),
        ("unavailable", "Tracing unavailable"),
        ("remote", "worker logs"),
    ],
)
def test_trace_coverage(tmp_path, capsys, mode, message):
    rows = [json.loads(line) for line in (DATA / "trace.jsonl").read_bytes().splitlines()]
    rows[4]["mode"] = mode
    del rows[5]
    path = tmp_path / "incomplete.jsonl"
    path.write_bytes(b"".join(map(encode, rows)))
    for main, args in [(trace_cli.main, ["--replay", str(path)]), (usage_cli.main, [str(path)])]:
        assert main([*args, "--hints", "always"]) == 0
        err = capsys.readouterr().err
        assert message in err and "bst-impact" not in err


@pytest.mark.parametrize(
    "args",
    [
        ["bst-trace", "--replay", str(DATA / "trace.jsonl")],
        ["bst-usage", str(DATA / "trace.jsonl")],
        ["bst-snapshot", "--from-snapshot", str(DATA / "after.json")],
    ],
)
def test_piped_json(args):
    def pipe(mode):
        return subprocess.run([*args, "--format", "json", "--hints", mode], capture_output=True, check=True, timeout=15)

    quiet, guided = pipe("never"), pipe("always")
    assert quiet.stdout == guided.stdout and not quiet.stderr and guided.stderr
    if args[0] != "bst-snapshot":
        check(args[0], json.loads(guided.stdout))


def test_sbom_unbound_and_provider(evidence, capsys):
    image, _, opts, sha = evidence
    image = image.rename(image.with_name("image '1' $(echo private).tar"))
    args = [
        "--image",
        str(image),
        "--link",
        *map(str, opts["links"][0]),
        "--transform",
        *map(str, opts["transforms"][0]),
    ]
    assert sbom_cli.main([*args, "--json", "--hints", "never"]) == 0
    plain = capsys.readouterr()
    assert sbom_cli.main([*args, "--json", "--hints", "always"]) == 0
    guided = capsys.readouterr()
    assert plain.out == guided.out and not plain.err
    check("bst-sbom", json.loads(guided.out))
    assert "--archive /opt/libcodec.a FILE" in guided.err and "decode.o" in guided.err
    audit, explain = commands(guided.err)
    assert audit == ["bst-sbom", *args, "--analyze-elf", "--json"]
    assert sbom_cli.main(explain[1:]) == 0
    capsys.readouterr()
    position = args.index("--transform")
    args[position:position] = ["--archive", *map(str, opts["archives"][0])]
    assert sbom_cli.main([*args, "--hints", "always"]) == 0
    audit, provider = commands(capsys.readouterr().err)
    assert provider == ["bst-sbom", *args, "--provider", sha]
    assert sbom_cli.main([*provider[1:], "--json"]) == 0
    check("bst-sbom", json.loads(capsys.readouterr().out))


def test_sbom_root_and_saved_inventory(evidence, tmp_path, capsys):
    image, report, _, _ = evidence
    elf = tmp_path / "ELF data.json"
    elf.write_text(json.dumps(report))
    args = ["--image", str(image), "--elf", str(elf)]
    assert sbom_cli.main([*args, "--json", "--hints", "always"]) == 0
    result = capsys.readouterr()
    saved = tmp_path / "saved.json"
    saved.write_text(result.out)
    assert "/usr/bin/player" in result.err and "missing.so" in result.err
    (needed,) = commands(result.err)
    assert needed == ["bst-sbom", *args, "--needed=missing.so"]
    assert sbom_cli.main([*needed[1:], "--hints", "always"]) == 0
    (root,) = commands(capsys.readouterr().err)
    assert root == ["bst-sbom", *args, "--file=/usr/bin/player"]
    assert sbom_cli.main(root[1:]) == 0
    capsys.readouterr()
    search = ["--report", "first", str(saved), "--report", "second", str(saved)]
    assert sbom_cli.main([*search, "--file=/usr/bin/player", "--hints", "always"]) == 0
    first, second = commands(capsys.readouterr().err)
    assert first == ["bst-sbom", *search[:3], "--needed=missing.so"]
    assert second == ["bst-sbom", *search[3:], "--needed=missing.so"]
    assert sbom_cli.main(second[1:]) == 0
    capsys.readouterr()
    incomplete = ["--image", str(image), "--baseline", str(saved), "--check", "--json"]
    assert sbom_cli.main([*incomplete, "--hints", "never"]) == 2
    quiet = capsys.readouterr()
    assert sbom_cli.main([*incomplete, "--hints", "always"]) == 2
    guided = capsys.readouterr()
    assert quiet.out == guided.out and not quiet.err and guided.err


def linker_run(tmp_path, path="/usr/bin/ld"):
    graph = json.loads((DATA / "usage-graph.json").read_text())
    events = [json.loads(line) for line in (DATA / "usage-tool.jsonl").read_text().splitlines()]
    for name, digit in (("lld", "e"), ("binutils", "d")):
        provider = name + ".bst"
        key = digit * 64
        graph["nodes"][provider] = dict(graph["nodes"]["tool.bst"], key=key)
        graph["edges"].append({"from": "app.bst", "to": provider, "types": ["build"]})
        graph["cache_state"][provider] = "buildable"
        stage = dict(events[2], provider=provider, artifact=f"demo/{name}/{key}", paths=[path])
        events.insert(4, stage)
    events.insert(-3, dict(events[-4], path=path))
    journal = tmp_path / "run.jsonl"
    journal.write_bytes(b"".join(map(encode, events)))
    (tmp_path / "graph.json").write_text(json.dumps(graph))
    return journal


def test_after_trace_walkthrough(tmp_path):
    from bst_tools.tree.lint import check as lint, policy
    from bst_tools.tree.model import read_snapshot

    journal = linker_run(tmp_path)
    root = DATA.parents[2]
    section = (root / "README.md").read_text().split("### After bst-trace", 1)[1]
    steps = section.split("```sh\n", 1)[1].split("```", 1)[0].splitlines()
    doctor, run, detail, filtered, owners, review, simulation = [
        subprocess.run(shlex.split(step), cwd=tmp_path, capture_output=True, text=True, check=True, timeout=20)
        for step in steps
    ]
    assert "trace.matches" in doctor.stdout and "#1 app.bst" in run.stdout
    assert json.loads(detail.stdout)["attempts"][0]["element"] == "app.bst"
    providers, ambiguous = filtered.stdout.split("Ambiguous inputs for the whole attempt")
    assert "unobserved   lib.bst" in providers and "/usr/bin/ld" not in providers
    assert "action 1   execve (executed) '/usr/bin/ld'" in ambiguous and "lib.bst" not in ambiguous
    assert shlex.split(steps[4]) in commands(filtered.stderr)
    assert "owner 1   staged before first action   binutils.bst" in owners.stdout
    assert "owner 2   staged before first action   lld.bst" in owners.stdout
    assert owners.stdout.count("overlapping-path") == 2
    assert "unobserved   lib.bst" in review.stdout
    assert "lib.bst   build+run -> run" in simulation.stdout and "1 eligible build role" in simulation.stdout
    with journal.open("rb") as trace:
        graph = read_snapshot(tmp_path / "graph.json")
        decision = lint(graph, policy(root / "examples/lint-usage.yml"), traces=[trace], fail_on="warning")
    assert not decision["failed"]
    assert [row["to"] for row in decision["findings"]] == ["lib.bst"]
    assert decision["usage"][0]["unknown_providers"] == ["binutils.bst", "lld.bst"]


def test_ambiguous_path_hint_is_replayable(tmp_path, capsys, monkeypatch):
    path = "/bin/ld 'alt' $(false)"
    journal = linker_run(tmp_path, path).rename(tmp_path / "saved 'trace'")
    size = str(journal.stat().st_size)
    args = [str(journal), "--provider", "lib.bst", "--only-unobserved", "--max-bytes", size]
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
    assert usage_cli.main([*args, "--json"]) == 0
    plain = capsys.readouterr()
    assert not plain.err
    assert usage_cli.main([*args, "--json", "--hints", "always"]) == 0
    guided = capsys.readouterr()
    assert guided.out == plain.out
    _, query = commands(guided.err)
    assert query == ["bst-usage", str(journal), "--max-bytes", size, "--consumer=app.bst", "--file", path]
    assert trace_cli.main(["--replay", str(journal), "--max-bytes", size, "--hints", "always"]) == 0
    assert query in commands(capsys.readouterr().err)
    snapshot = subprocess.run(
        ["bst-usage", *args, "--snapshot", "-", "--hints", "always"],
        input=(tmp_path / "graph.json").read_bytes(),
        capture_output=True,
        check=True,
        timeout=15,
    )
    assert query in commands(snapshot.stderr.decode())
    assert usage_cli.main([*query[1:], "--json", "--hints", "always"]) == 0
    result = capsys.readouterr()
    assert "--file" not in result.err
    attempt = json.loads(result.out)["attempts"][0]
    assert [owner["provider"] for owner in attempt["owner_candidates"][path]] == ["binutils.bst", "lld.bst"]
    assert usage_cli.main([*args, "--hints", "never"]) == 0
    assert not capsys.readouterr().err
    stdin = subprocess.run(
        ["bst-usage", "-", "--hints", "always"], input=journal.read_bytes(), capture_output=True, check=True, timeout=15
    )
    assert not commands(stdin.stderr.decode())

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
"""Exercise streaming journal budgets from the four offline dependency commands."""

import io
import json
import shlex
import sys
from pathlib import Path

import pytest

from bst_tools.core.json_input import BATCH_LIMIT
from bst_tools.tree import impact_cli, lint, optimize, trace, usage_cli
from bst_tools.tree.model import read_snapshot
from bst_tools.tree.usage_review import collect

DATA = Path(__file__).parent / "contracts"
SNAPSHOT = str(DATA / "usage-graph.json")
TOOL = DATA / "usage-tool.jsonl"
JOURNAL = TOOL.read_bytes()
REVIEWS = (lint.main, impact_cli.main, optimize.main)
ALL = (usage_cli.main, *REVIEWS)


def args(command, path):
    options = ["--snapshot", SNAPSHOT, "--json"]
    if command is usage_cli.main:
        return [*options, str(path), "--only-unobserved"]
    if command is not lint.main:
        options.extend(["--suggest-build", "app.bst"])
    return [*options, "--trace", str(path)]


def reject(command, options, capsys, *expected):
    assert command(options) == 2
    result = capsys.readouterr()
    assert not result.out and "bst-impact --" not in result.err
    for text in expected:
        assert text in result.err


def test_a37_large_journal_matches_small_fixture(tmp_path, capsys):
    large = tmp_path / "large run.jsonl"
    prefix, marker, tail = JOURNAL.partition(b'{"kind":"request"')
    request = json.dumps({"kind": "request", "attempt": 1, "executable": "x" * 60000}).encode() + b"\n"
    with large.open("wb") as output:
        output.write(prefix)
        for _ in range(1120):
            output.write(request)
        output.write(marker + tail)
    assert large.stat().st_size == 67_259_532

    for command in ALL:
        options = args(command, large)
        reject(command, options, capsys, str(large), f"--max-bytes {trace.DEFAULT_LIMIT}", "line 1122")
        assert command(args(command, TOOL)) == 0
        reference = capsys.readouterr().out
        assert command([*options, "--max-bytes", "75497472"]) == 0
        assert capsys.readouterr().out == reference


@pytest.mark.parametrize("command", ALL)
def test_stdin_exact_journal_and_record_limits(command, monkeypatch, capsys):
    first, rest = JOURNAL.split(b"\n", 1)
    data = first.ljust(trace.RECORD_LIMIT - 1) + b"\n" + rest
    options = args(command, "-")
    for extra, limit, error in (
        (b"", len(data), None),
        (b"", len(data) - 1, f"--max-bytes {len(data) - 1}"),
        (b" ", len(data) * 2, f"Record byte limit {trace.RECORD_LIMIT}"),
    ):
        stream = io.TextIOWrapper(io.BytesIO(extra + data))
        monkeypatch.setattr(sys, "stdin", stream)
        flags = [*options, "--max-bytes", str(limit)]
        if error:
            reject(command, flags, capsys, error)
        else:
            assert command(flags) == 0
            assert json.loads(capsys.readouterr().out)["format_version"] == 1
        assert not stream.closed


@pytest.mark.parametrize("command", REVIEWS)
def test_aggregate_and_invalid_second_journal(command, tmp_path, capsys):
    second = tmp_path / "second.jsonl"
    other = JOURNAL.replace(b"tool-only", b"other-run")
    second.write_bytes(other)
    total = len(JOURNAL) * 2
    flags = [*args(command, TOOL), "--trace", str(second), "--max-bytes", str(len(JOURNAL))]
    assert command([*flags, "--max-total-bytes", str(total)]) == 0
    result = json.loads(capsys.readouterr().out)
    if command is lint.main:
        assert [row["to"] for row in result["findings"] if row["id"] == "unused-build"] == ["lib.bst"]
    else:
        assert result["usage"]["eligible"] == ["lib.bst"]
    for limit in (total - 1, len(JOURNAL)):
        reject(
            command,
            [*flags, "--max-total-bytes", str(limit)],
            capsys,
            "current trace 2",
            str(second),
            f"--max-total-bytes {limit}",
        )
    # Even with room in the total, the second input must respect its own cap.
    second.write_bytes(b" " + other)
    reject(command, flags, capsys, "current trace 2", str(second), f"--max-bytes {len(JOURNAL)}")
    for raw, error in ((JOURNAL, "Duplicate trace run"), (other[: other.rfind(b'{"kind":"end"')], "Incomplete trace")):
        second.write_bytes(raw)
        reject(command, flags, capsys, str(second), error)
    reject(command, ["--snapshot", SNAPSHOT, "--max-bytes", "1"], capsys, "require --trace")


def test_lint_budget_and_run_ids_are_per_side(tmp_path, capsys):
    other = tmp_path / "new.jsonl"
    other.write_bytes(JOURNAL.replace(b"tool-only", b"other-run"))
    flags = [
        *args(lint.main, TOOL),
        "--baseline",
        SNAPSHOT,
        "--baseline-trace",
        str(TOOL),
        "--max-total-bytes",
        str(len(JOURNAL)),
    ]
    assert lint.main(flags) == 0
    assert not json.loads(capsys.readouterr().out)["findings"]
    reject(
        lint.main,
        [*flags, "--baseline-trace", str(other)],
        capsys,
        "baseline trace 2",
        str(other),
        "--max-total-bytes",
    )


def test_shared_allowance_caps_nonseekable_reads():
    class Pipe(io.BytesIO):
        def seek(self, *args):
            pytest.fail("Replay must not seek")

        def readline(self, size):
            assert 0 < size <= 12
            return super().readline(size)

    stream = Pipe(JOURNAL)
    with pytest.raises(ValueError, match="current trace 2.*--max-total-bytes"):
        collect(read_snapshot(SNAPSHOT), "app.bst", [io.BytesIO(JOURNAL), stream], max_total_bytes=len(JOURNAL) + 11)
    assert stream.tell() == 12


@pytest.mark.parametrize("size", [len(JOURNAL), 72 * 1024 * 1024, BATCH_LIMIT + 1])
def test_impact_hint_replays_with_chosen_limit(size, capsys):
    assert usage_cli.main([*args(usage_cli.main, TOOL), "--max-bytes", str(size), "--hints", "always"]) == 0
    (hint,) = [shlex.split(line) for line in capsys.readouterr().err.splitlines() if line.startswith("    bst-impact")]
    assert hint[hint.index("--max-bytes") + 1] == str(size)
    if size > BATCH_LIMIT:
        assert hint[hint.index("--max-total-bytes") + 1] == str(size)
    assert impact_cli.main([*hint[1:], "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["usage"]["eligible"] == ["lib.bst"]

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
"""Validate the public mode-specific schemas against actual command output."""

import io
import json
import shutil
import tarfile

import pytest
from jsonschema import Draft202012Validator

from bst_tools.blame.cli import main as blame
from bst_tools.diff.cli import main as diff
from bst_tools.elf.cli import main as elf
from bst_tools.grep.cli import main as grep
from bst_tree import api


def test_registry():
    seen = set()
    for entry in api.output_contracts():
        command, mode, version, framing = (entry[key] for key in ("command", "mode", "version", "framing"))
        schema = api.report_schema(command, version, mode=mode, framing=framing)
        assert schema["x-contract"] == entry
        assert (command, mode, version, framing) not in seen
        seen.add((command, mode, version, framing))
        if framing == "jsonl":
            assert schema["x-stream"]["terminal"] == "summary"
        Draft202012Validator.check_schema(schema)
    assert len(seen) == 16
    assert ("bst-cas", "turnover", 1, "json") in seen
    assert ("bst-cas", "explore", 1, "json") in seen
    for mode, framing in ((None, "json"), ("stats", "jsonl"), ("grep", "json"), ("unknown", "json")):
        with pytest.raises(ValueError):
            api.report_schema("bst-cas", mode=mode, framing=framing)
    for version in (True, 1.0, 2):
        with pytest.raises(ValueError):
            api.report_schema("bst-diff", version)


@pytest.fixture
def archive(tmp_path):
    path = tmp_path / "test.tar"
    with tarfile.open(path, "w") as tar:
        data = b"before\nneedle\n"
        member = tarfile.TarInfo("file")
        member.size = len(data)
        tar.addfile(member, io.BytesIO(data))
    return str(path)


def test_documents(archive, capsys):
    assert diff([archive, archive, "--archives", "--json", "--all"]) == 0
    report = json.loads(capsys.readouterr().out)
    validator = Draft202012Validator(api.report_schema("bst-diff"))
    validator.validate(report)
    assert not validator.is_valid(dict(report, comparison="unknown"))
    assert elf(["--json"]) == 2
    error = json.loads(capsys.readouterr().out)
    for command, mode in (("bst-elf", None), ("bst-cas", "elf")):
        validator = Draft202012Validator(api.report_schema(command, mode=mode))
        validator.validate(error)
        assert not validator.is_valid(dict(error, complete=True))


@pytest.mark.parametrize("command", ["bst-blame", "bst-grep"])
def test_streams(archive, capsys, command):
    if command == "bst-grep" and not shutil.which("rg"):
        pytest.skip("Needs ripgrep")
    run, args, modes = (
        (blame, ["/file"], ["blame", "find"])
        if command == "bst-blame"
        else (grep, ["--context", "1", "needle"], ["grep", "grep-sources"])
    )
    assert run(["--archive", "A", archive, "--json", *args]) == 0
    raw = capsys.readouterr().out.encode()
    rows = [json.loads(line) for line in raw.splitlines()]
    assert len(rows) >= 2
    for name, mode in [(command, None), *(("bst-cas", m) for m in modes)]:
        schema = api.report_schema(name, mode=mode, framing="jsonl")
        validator = Draft202012Validator(schema)
        for row in rows:
            validator.validate(row)
        assert not validator.is_valid(dict(rows[0], type="unknown"))
        assert api.validate_stream(name, io.BytesIO(raw), mode=mode, validate_record=validator.validate) == rows[-1]
    first, last = raw.splitlines(keepends=True)[0], raw.splitlines(keepends=True)[-1]
    for data in (
        b"",
        raw[:-1],
        raw[: -len(last)],
        raw + last,
        raw + first,
        last,
        raw.replace(b'"format_version": 1', b'"format_version": true', 1),
        raw.replace(b'"type":', b'"type":null,"type":', 1),
    ):
        with pytest.raises(ValueError):
            api.validate_stream(command, io.BytesIO(data))
    for limits in ({"total_limit": len(raw) - 1}, {"record_limit": len(first) - 1}):
        with pytest.raises(ValueError):
            api.validate_stream(command, io.BytesIO(raw), **limits)


def test_error_and_incomplete_summary():
    error = {"format_version": 1, "type": "error", "message": "missing input"}
    summary = {
        "format_version": 1,
        "type": "summary",
        "selected": 1,
        "failed": 1,
        "searched": 0,
        "matched_files": 0,
        "matched_lines": 0,
        "complete": False,
    }
    validator = Draft202012Validator(api.report_schema("bst-grep", framing="jsonl"))
    validator.validate(error)
    validator.validate(summary)
    raw = (json.dumps(error) + "\n").encode()
    with pytest.raises(ValueError, match="Missing terminal"):
        api.validate_stream("bst-grep", io.BytesIO(raw))
    raw += (json.dumps(summary) + "\n").encode()
    assert not api.validate_stream("bst-grep", io.BytesIO(raw))["complete"]

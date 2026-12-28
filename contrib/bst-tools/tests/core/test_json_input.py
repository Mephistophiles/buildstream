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
"""Strict JSON must apply to unused extensions as well as required fields."""

from io import BytesIO

import pytest

from bst_tools.core import json_input as reader
from bst_tools.elf.resolve import load_profile
from bst_tools.tree.build_history import read_history
from bst_tools.tree.lint_metrics import read_sizes
from bst_tools.tree.review_bindings import read_report
from bst_tools.tree.trace import records


@pytest.mark.parametrize(
    "raw",
    [
        b'{"x":{"a":1,"a":2}}',
        b'{"a":NaN}',
        b"[Infinity]",
        b"[-Infinity]",
        b"[1e400]",
        b'{"a":',
        b"{}{}",
        b'["\xff"]',
    ],
)
def test_invalid_document(raw):
    with pytest.raises(ValueError):
        reader.document(BytesIO(raw))


@pytest.mark.parametrize("load", [load_profile, read_history, read_sizes, read_report])
def test_saved_documents(tmp_path, monkeypatch, load):
    file = tmp_path / "input.json"
    for raw, message in [(b'{"x":0,"x":1}', "Duplicate"), (b'{"x":1e999}', "Non-finite"), (b'{"x":', "Expecting")]:
        file.write_bytes(raw)
        with pytest.raises(ValueError, match=message):
            load(file)
    file.write_bytes(b'{"format_version":77}')
    with pytest.raises(ValueError):
        load(file)
    monkeypatch.setattr(reader, "DOCUMENT_LIMIT", 4)
    with pytest.raises(ValueError, match="exceeds 4"):
        load(file)


def test_short_reads_and_distinct_limits(monkeypatch):
    class Fragmented(BytesIO):
        def read(self, size):
            return super().read(min(1, size))

    monkeypatch.setattr(reader, "DOCUMENT_LIMIT", 2)
    assert reader.document(Fragmented(b"{}")) == {}
    with pytest.raises(ValueError, match="Document"):
        reader.document(Fragmented(b"{} "))
    assert list(reader.records(BytesIO(b"{}\n"), budget=reader.Budget(3), limit=3)) == [(1, {})]
    with pytest.raises(ValueError, match="Record byte"):
        list(reader.records(BytesIO(b"{}\n"), budget=reader.Budget(3), limit=2))
    with pytest.raises(ValueError, match="Aggregate"):
        list(reader.records(BytesIO(b"{}\n{}\n"), budget=reader.Budget(5), limit=3))


@pytest.mark.parametrize("line", [b'{"kind":"x","kind":"x"}\n', b'{"kind":"x","extension":1e400}\n', b'{"kind":"x"}'])
def test_bad_journal_record(line):
    with pytest.raises(ValueError):
        list(records(BytesIO(line), len(line)))


def test_cli_imports_exit_two(tmp_path, capsys):
    from bst_tools.tree.build_history_cli import main as history
    from bst_tools.tree.plan_cli import main as plan
    from bst_tools.tree.trace_cli import main as trace

    path = tmp_path / "saved.json"
    path.write_text('{"format_version":1,"format_version":1}')
    for main, args in [(history, ["--merge", str(path), "log"]), (plan, ["--from-plan", str(path), "--actual", "log"])]:
        assert main(args) == 2
        output = capsys.readouterr()
        assert "Duplicate" in output.err and not output.out
    path.write_text(
        '{"kind":"run","format_version":1,"run_id":"r","bst_version":"2","targets":["x"]}\n'
        '{"kind":"stats","dropped":0}\n{"kind":"end","exit_code":0}'
    )
    assert trace(["--replay", str(path), "--json"]) == 2
    output = capsys.readouterr()
    assert "Truncated" in output.err and not output.out


@pytest.mark.parametrize("opening,closing", [(b"[", b"]"), (b'{"x":', b"}")])
def test_nesting_boundary(opening, closing):
    limit = reader.NESTING_LIMIT
    raw = opening * limit + b'"/[]/"' + closing * limit
    reader.document(BytesIO(raw))
    with pytest.raises(ValueError, match="nesting"):
        reader.document(BytesIO(opening + raw + closing))
    with pytest.raises(ValueError, match="nesting"):
        reader.document(BytesIO(opening * 10000 + b"null" + closing * 10000))

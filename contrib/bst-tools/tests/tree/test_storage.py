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
import json
import subprocess
import sys
import zipfile
from dataclasses import replace

import pytest

from bst_tools.tree.diff_cli import closure_main, explain_main, graph_main
from bst_tools.tree.headless import main_print
from bst_tools.tree.model import read_snapshot, write_snapshot
from bst_tools.tree.plan_cli import main as plan
from bst_tools.tree.snapshot import main as snapshot
from bst_tools.tree.trends import trends
from bst_tools.tree.why import main as why
from .test_core import graph
from .test_input_diff import pair


@pytest.mark.parametrize("suffix", [".json", ".json.gz", ".bstsnap"])
@pytest.mark.parametrize("version", [1, 2, 3])
def test_roundtrip(tmp_path, suffix, version):
    original = graph() if version == 1 else pair()[1]
    if version == 2:
        original = replace(original, provenance=None)
    original.metadata["project"] = "сборка"
    original.cache_state = dict.fromkeys(original.nodes, "buildable")
    path = tmp_path / ("before" + suffix)
    write_snapshot(original, path)
    other = tmp_path / ("after" + suffix)
    write_snapshot(read_snapshot(path), other)
    assert path.read_bytes() == other.read_bytes()
    path = path.rename(tmp_path / "unknown")
    assert read_snapshot(path).as_dict() == original.as_dict()
    for level in ("graph", "details"):
        result = read_snapshot(path, level=level)
        expected = replace(original, provenance=None, details=original.details if level == "details" else None)
        assert result.as_dict() == expected.as_dict()


def test_reports_equal_across_mixed_formats(tmp_path, capsys):
    old, new = pair()
    new.nodes["app.bst"]["key"] = "b" * 64
    old.cache_state = new.cache_state = {"app.bst": "buildable"}
    a, b = [str(tmp_path / name) for name in ("before", "after")]

    def reports(left, right):
        write_snapshot(old, a, storage=left)
        write_snapshot(new, b, storage=right)
        outputs = []
        for command, args in (
            (graph_main, [a, b]),
            (graph_main, [a, b, "--format", "json"]),
            (closure_main, [a, b, "--format", "json"]),
            (explain_main, [a, b, "--history", "--format", "json"]),
            (main_print, ["--snapshot", a, "--format", "json"]),
            (main_print, ["--snapshot", a]),
            (why, ["--snapshot", a, "app.bst", "--format", "json"]),
            (plan, ["--snapshot", b, "--format", "json"]),
        ):
            status = command(args)
            out, err = capsys.readouterr()
            assert status == 0, err
            assert out
            outputs.append(out)
        return outputs, trends([a, b])

    reference = reports("json", "json")
    assert reports("gzip", "packed") == reports("packed", "gzip") == reference


def test_packed_skips_unused_sections(tmp_path, monkeypatch):
    path = tmp_path / "project.bstsnap"
    write_snapshot(pair()[1], path)
    opened = []
    original = zipfile.ZipFile.open

    def track(self, name, *args, **kwargs):
        opened.append(name)
        return original(self, name, *args, **kwargs)

    monkeypatch.setattr(zipfile.ZipFile, "open", track)
    assert read_snapshot(path, level="graph").format_version == 1
    assert opened == ["graph.json"]
    opened.clear()
    assert read_snapshot(path, level="details").format_version == 2
    assert opened == ["graph.json", "details.json"]


@pytest.mark.parametrize("storage", ["gzip", "packed"])
def test_conversion_via_pipe(tmp_path, storage):
    path = tmp_path / "in.json"
    write_snapshot(pair()[1], path)
    cmd = [
        sys.executable,
        "-c",
        "from bst_tools.tree.snapshot import main; raise SystemExit(main())",
        "--from-snapshot",
        "-",
    ]
    encoded = subprocess.check_output([*cmd, "--format", storage], input=path.read_bytes())
    assert encoded.startswith(b"PK" if storage == "packed" else b"\x1f\x8b")
    assert subprocess.check_output(cmd, input=encoded) == path.read_bytes()
    bad = tmp_path / "truncated"
    bad.write_bytes(encoded[:-10])
    assert snapshot(["--from-snapshot", str(bad), "-o", str(path)]) == 2
    assert read_snapshot(path).as_dict() == pair()[1].as_dict()


def test_capture_and_convert(tmp_path, monkeypatch):
    original = pair()[1]
    packed = tmp_path / "test.bstsnap"
    monkeypatch.setattr("bst_tools.tree.snapshot.capture", lambda *a, **kw: original)
    assert snapshot(["app.bst", "-o", str(packed)]) == 0
    assert zipfile.is_zipfile(packed)
    assert snapshot(["--from-snapshot", str(packed), "--format", "json", "-o", str(packed)]) == 0
    assert json.loads(packed.read_text()) == original.as_dict()
    assert snapshot(["--from-snapshot", str(packed), "app.bst"]) == 2
    assert snapshot(["--from-snapshot", str(packed), "--history"]) == 2
    assert snapshot(["--from-snapshot", str(packed), "--timeout", "300"]) == 2
    assert snapshot(["--from-snapshot", str(packed), "--output-limit", "8"]) == 2
    assert snapshot([]) == 2


@pytest.mark.parametrize("damage", ["missing", "extra", "storage", "history", "duplicate", "nonfinite"])
def test_invalid_packed_input(tmp_path, damage):
    path = tmp_path / "test.bstsnap"
    write_snapshot(pair()[1], path)
    with zipfile.ZipFile(path) as archive:
        data = {n: archive.read(n) for n in archive.namelist()}
    if damage == "missing":
        del data["details.json"]
    elif damage == "extra":
        data["../outside"] = b""
    elif damage == "storage":
        data["graph.json"] = json.dumps(dict(json.loads(data["graph.json"]), storage_version=True))
    elif damage == "history":
        data["provenance.jsonl"] = b"not-json"
    elif damage == "duplicate":
        data["provenance.jsonl"] *= 2
    else:
        data["provenance.jsonl"] = data["provenance.jsonl"].replace(b'"line":12', b'"line":1e500')
    with zipfile.ZipFile(path, "w") as archive:
        for name, value in data.items():
            archive.writestr(name, value)
    if damage in ("history", "duplicate", "nonfinite"):
        assert read_snapshot(path, level="details").format_version == 2
    else:
        with pytest.raises(ValueError):
            read_snapshot(path, level="graph")
    with pytest.raises(ValueError):
        read_snapshot(path)
    assert snapshot(["--from-snapshot", str(path)]) == 2


@pytest.mark.parametrize("storage", ["json", "gzip", "packed"])
def test_failed_write_is_atomic(tmp_path, storage):
    path = tmp_path / "existing"
    path.write_bytes(b"previous")
    broken = pair()[0]
    broken.provenance["app.bst"]["entries"][0]["raw"] = object()
    with pytest.raises(TypeError):
        write_snapshot(broken, path, storage=storage)
    assert path.read_bytes() == b"previous"
    assert list(tmp_path.iterdir()) == [path]

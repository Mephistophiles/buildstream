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
"""Both CLI import paths must establish the same evidence invariants."""

import json

import pytest

from bst_tools.core import json_input
from bst_tools.tree.sbom import analyze
from bst_tools.tree.sbom_cli import main
from bst_tools.tree.sbom_diff import read_baseline

from . import test_sbom
from .test_contracts import check
from .test_sbom import stream

evidence = test_sbom.evidence


def reject(image, path, report, capsys, field=""):
    path.write_text(json.dumps(report))
    for options in (["--report", "img", str(path), "--file", "/lib"], ["--image", str(image), "--baseline", str(path)]):
        assert main([*options, "--json"]) == 2
        result = capsys.readouterr()
        assert not result.out and str(path) in result.err and field in result.err


@pytest.mark.parametrize("key", ["unresolved", "unmatched_members", "ambiguous_outputs", "script_gaps", "lto_gaps"])
@pytest.mark.parametrize("value", [-1, 7, True, 0.0, "0", None])
def test_counter_mutations(evidence, tmp_path, capsys, key, value):
    image, _, opts, _ = evidence
    report = analyze(image, **opts)
    report["coverage"][key] = value
    reject(image, tmp_path / "bad.json", report, capsys, key)


def test_absent_tables_are_unknown(evidence):
    image, _, opts, _ = evidence
    report = analyze(image, **opts)
    for field in ("script_gaps", "lto_gaps", "ambiguous_outputs"):
        del report["coverage"][field]
    derived = read_baseline(stream(report))
    assert derived["coverage"]["lto_gaps"] == derived["coverage"]["script_gaps"] == 0
    for table in ("scripts", "lto"):
        del report[table]
    for step in report["transforms"]:
        del step["status"]
    legacy = read_baseline(stream(report))
    check("bst-sbom", legacy)
    assert not {"lto_gaps", "script_gaps"} & legacy["coverage"].keys()


@pytest.mark.parametrize("mutation", ["member", "lto", "sections", "map", "script", "inputs", "edge", "candidate"])
def test_missing_or_changed_reference(evidence, tmp_path, capsys, mutation):
    image, elf, opts, sha = evidence
    output, link_map = opts["links"][0]
    link_map.write_text("VMA LMA Size Align Out In Symbol\n 100 100 10 1 lto.tmp:(.text)\n 101 101 4 1 decode\n")
    module = "/opt/libcodec.a(decode.o at 8)"
    resolution = tmp_path / "resolution"
    resolution.write_text(f"{module}\n-r={module},decode,p\n")
    script = tmp_path / "script"
    script.write_text("GROUP(/opt/libcodec.a)")
    report = analyze(
        image, elf=stream(elf), scripts=[(output, script)], lto=[(output, resolution)], provider=sha, **opts
    )
    assert read_baseline(stream(report)) == report
    if mutation == "member":
        report["members"].clear()
    elif mutation == "lto":
        report["lto"].clear()
    elif mutation == "sections":
        report["members"][0]["sections"] = [True]
    elif mutation == "map":
        report["lto"][0]["map_sha256"] = "0" * 64
    elif mutation == "script":
        report["scripts"][0]["inputs"][0]["members"] = ["other.o"]
    elif mutation == "inputs":
        report["scripts"][0]["inputs"] = {}
    elif mutation == "edge":
        report["selection"]["matches"][0]["edges"][0]["ref"] = -1
    else:
        report["requirements"][0]["candidates"][0]["links"] = []
    reject(image, tmp_path / "bad.json", report, capsys)


@pytest.mark.parametrize("refs", [[False], [-1], [1], [], "0"])
def test_dynamic_script_refs(evidence, tmp_path, capsys, refs):
    image, elf, opts, _ = evidence
    player, script = tmp_path / "player", tmp_path / "script"
    player.write_bytes(b"\x7fELFplayer")
    script.write_text("INPUT(/lib/libmedia.so)")
    report = analyze(image, elf=stream(elf), links=[(player, opts["links"][0][1])], scripts=[(player, script)])
    assert read_baseline(stream(report)) == report
    report["scripts"][0]["inputs"][0]["requirements"] = refs
    reject(image, tmp_path / "bad.json", report, capsys)


def test_aggregate_report_budget(evidence, tmp_path, monkeypatch, capsys):
    image, _, opts, _ = evidence
    path = tmp_path / "image.json"
    path.write_text(json.dumps(analyze(image, **opts)))
    monkeypatch.setattr(json_input, "BATCH_LIMIT", path.stat().st_size * 2 - 1)
    args = ["--report", "A", str(path), "--file", "/lib", "--json"]
    assert main(args) == 0
    check("bst-sbom", json.loads(capsys.readouterr().out))
    assert main([*args, "--report", "B", str(path)]) == 2
    result = capsys.readouterr()
    assert not result.out and "Aggregate" in result.err

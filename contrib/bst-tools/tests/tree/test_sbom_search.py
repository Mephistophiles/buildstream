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
"""Cross-image lookup and conservative provenance under optimization and stripping."""

import json
import tarfile

import pytest
from . import test_sbom
from .test_contracts import check
from .test_sbom import stream

from bst_tools.tree.link_map import digest
from bst_tools.tree.link_script import inputs
from bst_tools.tree.sbom import analyze
from bst_tools.tree.sbom_cli import main, render

evidence = test_sbom.evidence


def save(path, report):
    path.write_text(json.dumps(report))
    return str(path)


@pytest.mark.parametrize("flavor", ["llvm", "thin", "gcc"])
def test_lto_and_group(evidence, tmp_path, flavor):
    image, elf, opts, sha = evidence
    output, link_map = opts["links"][0]
    resolutions = tmp_path / "resolution.txt"
    if flavor == "gcc":
        link_map.write_text("""Linker script and memory map
 .text 0x100 0x10 media.so.ltrans0.ltrans.o
                0x101 decode
 .text.dead 0x110 0x0 media.so.ltrans0.ltrans.o
                0x110 discarded
""")
        resolutions.write_text("""1
/opt/libcodec.a@0x44 2
194 4c7dadff PREVAILING_DEF_IRONLY_EXP decode
196 4c7dadff PREVAILING_DEF discarded
""")
    else:
        module = "/opt/libcodec.a(decode.o at 8)"
        obj = "media.so.lto.o" if flavor == "llvm" else "/opt/media.so.lto.libcodec.a(decode.o at 8).o"
        link_map.write_text(f"""   VMA    LMA   Size Align Out In Symbol
  100 100 10 1         {obj}:(.text)
  101 101  4 1                 decode
  110 110  0 1         {obj}:(.text.dead)
  110 110  3 1                 discarded
""")
        resolutions.write_text(f"{module}\n-r={module},decode,plx\n-r={module},discarded,p\n-r={module},other,x\n")
    missing = analyze(image, provider=sha, **opts)
    assert missing["coverage"]["lto_gaps"] == 1 and not missing["selection"]["matches"]
    script = tmp_path / "libcodec.so"
    script.write_text('/* library */ OUTPUT_FORMAT(elf64-x86-64) GROUP ("/opt/libcodec.a", AS_NEEDED(-lunused))')
    opts.update(lto=[(output, resolutions)], scripts=[(output, script)])
    result = analyze(image, elf=stream(elf), provider=sha, **opts)
    check("bst-sbom", result)
    assert {row["symbol"]: row["status"] for row in result["lto"]} == {"decode": "emitted", "discarded": "not-observed"}
    assert result["members"][0]["lto_symbols"] == ["decode"]
    assert result["coverage"]["lto_gaps"] == result["coverage"]["script_gaps"] == 1
    found, conditional = result["scripts"][0]["inputs"]
    assert found["archive_sha256"] == sha and found["members"] == ["decode.o"]
    assert conditional["directives"] == ["GROUP", "AS_NEEDED"] and conditional["status"] == "unresolved"
    assert result["selection"]["matches"][0]["path"] == "/usr/bin/player"
    assert "decode" in render(result)
    resolutions.write_text(resolutions.read_text().replace("at 8", "at 7").replace("@0x44", "@0x43"))
    with pytest.raises(ValueError, match="offset"):
        analyze(image, **opts)


def test_lto_ambiguous_symbol_and_wrong_object(evidence, tmp_path):
    image, _, opts, sha = evidence
    output, link_map = opts["links"][0]
    link_map.write_text("""VMA LMA Size Align Out In Symbol
  100 100 10 1         lto.tmp:(.text)
  101 101  4 1                 decode
  110 110 10 1         media.lto.other.o:(.text)
  110 110  3 1                 other
""")
    resolution = tmp_path / "resolution.txt"
    opts["lto"] = [(output, resolution)]
    module = "/opt/libcodec.a(decode.o at 8)"
    resolution.write_text(f"{module}\n-r={module},decode,p\n-r={module},other,p\nobj\n-r=obj,decode,p\n")
    result = analyze(image, provider=sha, **opts)
    assert [row["status"] for row in result["lto"]] == ["ambiguous", "ambiguous"]
    assert not result["selection"]["matches"]
    resolution.write_text(f"{module}\n-r={module},decode,plxr\n")
    result = analyze(image, provider=sha, **opts)
    assert result["lto"][0]["status"] == "redefined" and not result["selection"]["matches"]
    for raw in ("", "bad", "one\n-r=another,name,p", "2\nincomplete 1\n"):
        resolution.write_text(raw)
        with pytest.raises(ValueError):
            analyze(image, **opts)


def test_script_dynamic_input_and_safe_directives(evidence, tmp_path):
    image, report, opts, sha = evidence
    player = tmp_path / "player"
    player.write_bytes(b"\x7fELFplayer")
    _, link_map = opts["links"][0]
    link_map.write_text("Linker script and memory map\nLOAD /opt/libcodec.a\n")
    script = tmp_path / "lib.so"
    script.write_text("""INCLUDE /never/open/me
SEARCH_DIR("/host")
SECTIONS{.text : { KEEP(*(.text)) } /* GROUP ( /opt/libcodec.a ) */ }
INPUT ( /usr/lib/libmedia.so /lib/libmedia.so AS_NEEDED ( /opt/libcodec.a ) )
""")
    result = analyze(image, elf=stream(report), provider=sha, links=[(player, link_map)], scripts=[(player, script)])
    assert not result["selection"]["matches"]
    include, search, layout, shared, alias, archive = result["scripts"][0]["inputs"]
    assert include["status"] == search["status"] == layout["status"] == "unresolved"
    assert shared["status"] == "resolved" and shared["requirements"] == [0]
    assert alias["status"] == "resolved" and alias["requirements"] == [0]
    assert archive["status"] == "not-observed"
    with pytest.raises(ValueError, match="matching"):
        analyze(image, scripts=[(player, script)], **opts)


@pytest.mark.parametrize("text", ["INPUT ( o", "/* unterminated", "GROUP(x))", "INCLUDE", "SECTIONS { .text : {}"])
def test_bad_script(text):
    with pytest.raises(ValueError):
        list(inputs(text.encode()))


def test_ambiguous_outputs_never_confirm_providers(evidence, tmp_path):
    image, report, opts, sha = evidence
    operation = opts["transforms"][0]
    _, first, final = operation
    other = tmp_path / "other"
    other.write_bytes(b"another build")
    alternative = ("objcopy", other, final)
    opts["transforms"] = [operation, alternative, operation]
    result = analyze(image, elf=stream(report), provider=sha, **opts)
    check("bst-sbom", result)
    assert len(result["transforms"]) == 2 and result["coverage"]["ambiguous_outputs"] == 1
    assert not result["selection"]["matches"]
    assert [row["path"] for row in result["selection"]["possible"]] == ["/usr/bin/player", "/usr/lib/libmedia.so"]
    assert "ambiguous" in render(result)
    opts["transforms"].reverse()
    assert result == analyze(image, elf=stream(report), provider=sha, **opts)
    reverse = analyze(image, elf=stream(report), filename="usr/bin/player", **opts)["selection"]
    assert not any(e["kind"] == "transform" for e in reverse["matches"][0]["edges"])
    assert {e["from"] for e in reverse["possible"][0]["edges"] if e["kind"] == "transform"} == {
        digest(first),
        digest(other),
    }
    opts["transforms"].append(("strip", final, first))
    with pytest.raises(ValueError, match="cycle"):
        analyze(image, **opts)


def test_saved_images_are_isolated_and_requeried(evidence, tmp_path, capsys):
    image, report, opts, sha = evidence
    a = save(tmp_path / "a.json", analyze(image, elf=stream(report), filename="/lib", **opts))
    b = save(tmp_path / "b.json", analyze(image, elf=stream(report)))
    c = save(tmp_path / "c.json", analyze(image, **opts))
    args = ["--report", "C", c, "--report", "B", b, "--report", "A", a]
    assert main([*args, "--provider", sha, "--format", "json"]) == 0
    result = json.loads(capsys.readouterr().out)
    check("bst-sbom", result)
    full, dynamic, static = result["images"]
    assert full["name"] == "A" and len(full["matches"]) == 2
    assert full["matches"][0]["edges"][0]["evidence"]["member"] == "decode.o"
    assert not dynamic["matches"]
    assert [r["path"] for r in static["matches"]] == ["/usr/lib/libmedia.so"]
    assert main([*args, "--needed", "missing.so"]) == 0
    assert capsys.readouterr().out.count("missing.so") == 2
    assert main([*args, "--file", "usr/bin/player"]) == 0
    assert "decode.o" in capsys.readouterr().out
    assert main([*args, "--provider", sha, "--report", "A", a]) == 2
    assert not capsys.readouterr().out


def test_raw_images(evidence, tmp_path, capsys):
    image, report, _, _ = evidence
    empty = tmp_path / "empty.tar"
    with tarfile.open(empty, "w"):
        pass
    args = ["--image", str(image), "--image", str(empty)]
    assert main([*args, "--file", "/usr/bin/player", "--format", "json"]) == 0
    result = json.loads(capsys.readouterr().out)
    check("bst-sbom", result)
    assert sorted(len(row["matches"]) for row in result["images"]) == [0, 1]
    elf = save(tmp_path / "elf.json", report)
    other = save(tmp_path / "none.json", dict(report, files=[], contexts=[]))
    assert main([*args, "--elf", elf, "--elf", other, "--needed", "libmedia.so", "--format", "json"]) == 0
    result = json.loads(capsys.readouterr().out)
    check("bst-sbom", result)
    (match,) = [row for item in result["images"] for row in item["matches"]]
    assert match["provider_sha256"] == report["files"][1]["sha256"]
    for flags in (
        [],
        ["--file", "/lib", "--elf", elf],
        ["--file", "/lib", "--link", "a", "b"],
        ["--format", "spdx-json"],
    ):
        assert main(args + flags) == 2 and not capsys.readouterr().out


def test_saved_ambiguity_is_recomputed(evidence, tmp_path, capsys):
    image, _, opts, sha = evidence
    _, source, after = opts["transforms"][0]
    other = tmp_path / "other"
    other.write_bytes(b"earlier")
    opts["transforms"].append(("strip", other, after))
    report = analyze(image, **opts)
    for row in report["transforms"]:
        row["status"] = "matched"
    out = tmp_path / "saved.json"
    args = ["--report", "img", str(out), "--provider", sha, "--format", "json"]
    save(out, report)
    assert main(args) == 0
    result = json.loads(capsys.readouterr().out)
    check("bst-sbom", result)
    (item,) = result["images"]
    assert item["coverage"]["ambiguous_outputs"] == 1
    assert not item["matches"] and item["possible"][0]["path"] == "/usr/lib/libmedia.so"
    report["transforms"].append({"kind": "strip", "before": digest(after), "after": digest(source)})
    save(out, report)
    assert main(args) == 2 and not capsys.readouterr().out

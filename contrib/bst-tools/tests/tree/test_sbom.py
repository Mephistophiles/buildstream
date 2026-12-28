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
"""Separate shipped bytes, static map evidence and root-scoped ELF requirements."""

import copy
import hashlib
import io
import json
import tarfile

import pytest
from .test_contracts import check

from bst_tools.tree.link_map import archive_index, digest, sections
from bst_tools.tree.sbom import analyze
from bst_tools.tree.sbom_cli import main, render


def ar_member(name, data=b"x"):
    return f"{name:<16}{0:<12}{0:<6}{0:<6}{644:<8}{len(data):<10}`\n".encode() + data + b"\n" * (len(data) % 2)


def elf(path, content, needed=()):
    return {
        "id": "image.bst::" + path,
        "owner": "image.bst",
        "path": path,
        "sha256": hashlib.sha256(content).hexdigest(),
        "elf": {"needed": list(needed), "interpreter": None},
    }


def dependency(source, target=None, *, status="resolved", needed="libmedia.so"):
    return {
        "from": source["id"],
        "kind": "needed",
        "needed": needed,
        "status": status,
        "searched": [target["path"]] if target else [],
        "candidates": [{k: target[k] for k in ("id", "owner", "path")} | {"links": []}] if target else [],
    }


def context(root, file, *dependencies, inherited=()):
    return {
        "root": root["id"],
        "file": file["id"],
        "inherited_rpath": list(inherited),
        "dependencies": list(dependencies),
    }


def stream(report):
    return io.BytesIO(json.dumps(report).encode())


@pytest.fixture
def evidence(tmp_path):
    app = b"\x7fELFplayer"
    shared = b"\x7fELFstripped"
    plugin = b"\x7fELFplugin"
    image = tmp_path / "image.tar"
    with tarfile.open(image, "w") as tar:
        for path, content in [
            ("/usr/lib/plugin.so", plugin),
            ("/usr/lib/libmedia.so", shared),
            ("/usr/bin/player", app),
        ]:
            obj = tarfile.TarInfo(path[1:])
            obj.size = len(content)
            tar.addfile(obj, io.BytesIO(content))
        alias = tarfile.TarInfo("lib")
        alias.type = tarfile.SYMTYPE
        alias.linkname = "/usr/lib"
        tar.addfile(alias)
    player = elf("/usr/bin/player", app, ["libmedia.so", "missing.so"])
    media = elf("/usr/lib/libmedia.so", shared)
    extra = elf("/usr/lib/plugin.so", plugin)
    dep = dependency(player, media)
    dep["searched"] = ["/lib/libmedia.so"]
    dep["candidates"][0]["links"] = ["image.bst::/lib"]
    report = {
        "format_version": 1,
        "query": "elf-dependencies",
        "coverage": {"complete": True},
        "profile": {"default_dirs": ["/lib"]},
        "files": [player, media, extra],
        "contexts": [
            context(player, player, dep, dependency(player, status="missing", needed="missing.so")),
            context(player, media),
            context(media, media),
            context(extra, extra),
        ],
    }
    linked = tmp_path / "original"
    linked.write_bytes(b"\x7fELFwith-debug-info")
    stripped = tmp_path / "stripped"
    stripped.write_bytes(shared)
    archive = tmp_path / "libcodec.a"
    archive.write_bytes(b"!<arch>\n" + ar_member("decode.o/") + ar_member("discarded.o/"))
    link_map = tmp_path / "link.map"
    link_map.write_text("""   VMA    LMA   Size Align Out In Symbol
  200   200    3  1       /opt/libcodec.a(decode.o):(.text.decode)
  200   200    0  1       /opt/libcodec.a(discarded.o):(.data)
  300   300    2  1       /opt/libcodec.a(decode.o):(.rodata)
""")
    opts = {
        "archives": [("/opt/libcodec.a", archive)],
        "links": [(linked, link_map)],
        "transforms": [("strip", linked, stripped)],
    }
    return image, report, opts, digest(archive)


def test_provider_to_image_and_file_origin(evidence):
    image, report, opts, sha = evidence
    result = analyze(image, elf=stream(report), provider=sha, **opts)
    check("bst-sbom", result)
    assert result["inventory_sha256"] == analyze(image)["inventory_sha256"]
    assert result == analyze(image, elf=stream(report), provider=sha, **opts)
    assert [row["path"] for row in result["files"]] == [
        "/lib",
        "/usr/bin/player",
        "/usr/lib/libmedia.so",
        "/usr/lib/plugin.so",
    ]
    assert result["coverage"]["unresolved"] == 1
    assert result["members"][0]["sections"] == [".rodata", ".text.decode"]
    assert len(result["members"]) == 1
    player, media = result["selection"]["matches"]
    assert [player["path"], media["path"]] == ["/usr/bin/player", "/usr/lib/libmedia.so"]
    assert [e["kind"] for e in player["edges"]] == ["member", "transform", "image", "requirement"]
    reverse = analyze(image, elf=stream(report), filename="usr/bin/player", **opts)
    assert any(edge["from"] == sha for edge in reverse["selection"]["matches"][0]["edges"])
    assert "missing.so" in render(reverse)
    assert not analyze(image, elf=stream(report), provider=sha, **(opts | {"transforms": []}))["selection"]["matches"]


def test_unbound_and_duplicate_members(evidence):
    image, report, opts, sha = evidence
    name, archive = opts["archives"][0]
    opts["archives"] = [("libcodec.a", archive)]
    result = analyze(image, elf=stream(report), provider=sha, **opts)
    assert not result["selection"]["matches"] and result["members"][0]["status"] == "unbound"
    assert result["coverage"]["unmatched_members"] == 1
    opts["archives"] = [(name, archive)]
    archive.write_bytes(archive.read_bytes() + ar_member("decode.o/"))
    result = analyze(image, elf=stream(report), provider=digest(archive), **opts)
    assert result["members"][0]["status"] == "ambiguous" and not result["selection"]["matches"]
    archive.write_bytes(b"!<arch>\n" + ar_member("other.o/"))
    with pytest.raises(ValueError, match="absent"):
        analyze(image, **opts)


def test_elf_context_disagreement_is_not_a_witness(evidence):
    image, report, opts, sha = evidence
    original = report["contexts"][0]
    second = copy.deepcopy(original)
    second["inherited_rpath"] = ["/private"]
    second["dependencies"][0]["status"] = "ambiguous"
    report["contexts"].append(second)
    result = analyze(image, elf=stream(report), provider=sha, **opts)
    assert [m["path"] for m in result["selection"]["matches"]] == ["/usr/lib/libmedia.so"]
    assert "context-dependent" in {r["status"] for r in result["requirements"]}


@pytest.mark.parametrize(
    "change", ["digest", "target", "duplicate", "context", "profile", "wrong-kind", "missing", "external"]
)
def test_stale_or_malformed_elf_evidence(evidence, change):
    image, report, opts, sha = evidence
    dep = report["contexts"][0]["dependencies"][0]
    if change == "digest":
        report["files"][0]["sha256"] = "a" * 64
    elif change == "target":
        dep["candidates"][0]["links"] = []
    elif change == "duplicate":
        report["files"].append(report["files"][0])
    elif change == "context":
        report["contexts"][0]["root"] = "missing"
    elif change == "profile":
        report["profile"] = None
    elif change == "wrong-kind":
        dep["kind"] = "runtime"
    elif change == "missing":
        report["contexts"][0]["dependencies"] = []
    elif change == "external":
        dep["candidates"][0]["path"] = "/opt/stale.so"
    with pytest.raises(ValueError):
        analyze(image, elf=stream(report), provider=sha, **opts)


def test_map_and_ar_parsing(tmp_path):
    data = b"""Archive member included to satisfy reference by file (symbol)
lib.a(o.o) other.o
Discarded input sections
 .text 0x123 0x2 lib.a(discarded.o)
Linker script and memory map
LOAD lib.a
 .text.long_function_name
         0x500 0x33 lib.a(o.o)
 .data 0x200 0x0 lib.a(empty.o)
"""
    assert list(sections(data)) == [("lib.a", "o.o", ".text.long_function_name")]
    archive = tmp_path / "test.a"
    archive.write_bytes(
        b"!<arch>\n" + ar_member("//", b"very-long-object-name.o/\n") + ar_member("/0") + ar_member("#1/5", b"bsd.o!")
    )
    assert archive_index(archive)[1] == {"very-long-object-name.o": 1, "bsd.o": 1}
    for data in (b"!<thin>\n", b"!<arch>\ninvalid", b"!<arch>\n" + ar_member("/9")):
        archive.write_bytes(data)
        with pytest.raises(ValueError):
            archive_index(archive)


def test_cli_input_errors_and_missing_coverage(evidence, capsys):
    image, *_ = evidence
    assert main(["--image", str(image), "--format", "json"]) == 0
    assert len(json.loads(capsys.readouterr().out)["coverage"]["unaudited"]) == 3
    for flags in (["--file", "../host"], ["--provider", "short"], ["--trace", "no.jsonl"], ["--file", "/absent"]):
        assert main(["--image", str(image), *flags]) == 2
        out = capsys.readouterr()
        assert out.err and not out.out


def test_trace_opens_are_separate_and_only_match_exact_paths(evidence):
    from .test_usage import ACTION, END, FINISH, HEADER, LIB, OPEN, START, STATS

    from bst_tools.tree.trace import encode

    image, _, opts, sha = evidence
    stage = dict(LIB, paths=["/opt/libcodec.a", "/usr/lib/libcodec.a"])
    rows = [HEADER, START, stage, ACTION, *(dict(OPEN, path=path) for path in stage["paths"]), FINISH, STATS, END]
    trace = io.BytesIO(b"".join(map(encode, rows)))
    result = analyze(image, trace=trace, consumer="app.bst", provider=sha, **opts)
    check("bst-sbom", result)
    (event,) = result["trace"]["attempts"][0]["opens"]
    assert event["path"] == "/opt/libcodec.a" and event["provider"] == "lib.bst"
    assert [row["path"] for row in result["selection"]["matches"]] == ["/usr/lib/libmedia.so"]


def test_transformation_cycle_and_partial_inventory(evidence):
    image, report, opts, _ = evidence
    _, a, b = opts["transforms"][0]
    with pytest.raises(ValueError, match="cycle"):
        analyze(image, transforms=[("strip", a, b), ("objcopy", b, a)])
    report["files"].pop()
    report["contexts"].pop()
    with pytest.raises(ValueError, match="omits ELF"):
        analyze(image, elf=stream(report))
    report["coverage"]["complete"] = False
    assert analyze(image, elf=stream(report))["coverage"]["unaudited"] == ["/usr/lib/plugin.so"]


def test_direct_elf_mode_requires_image_and_explicit_opt_in(evidence, capsys):
    from bst_tools.tree.sbom_cli import main as sbom

    image, _, _, _ = evidence
    for args in (
        ["--image", str(image), "--analyze-elf", "--elf", "-"],
        ["--image", str(image), "--elf-root", "/bin/x"],
        ["--image", str(image), "--profile", "profile.json"],
        ["--report", "sample", "saved.json", "--analyze-elf"],
    ):
        assert sbom(args) == 2
        assert "--analyze-elf" in capsys.readouterr().err
    assert sbom(["--image", str(image)]) == 0
    assert "ELF analysis absent" in capsys.readouterr().out

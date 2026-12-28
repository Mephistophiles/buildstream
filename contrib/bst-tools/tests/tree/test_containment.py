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
"""Containment requires exact regular members and a separate witness at every layer."""

import gzip
import io
import json
import tarfile

import pytest

from bst_tools.tree import containment, nested_tar, release
from bst_tools.tree.sbom_cli import main
from .test_contracts import check
from .test_release import build, cli, identity, output, save


def pack(entries, mtime=1):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w") as archive:
        for path, data in entries:
            info = tarfile.TarInfo(path)
            info.mtime = mtime
            if isinstance(data, tuple):
                info.type, info.linkname = data
                archive.addfile(info)
            else:
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
    return stream.getvalue()


def bundle(root, images):
    artifacts = []
    for name, data in images.items():
        path = root / (name + ".tar")
        path.write_bytes(data)
        artifacts.append((name, path))
    spec = dict(
        format_version=1,
        release="device",
        builds=[build("job-" + name, "repo/" + name, "arm64") for name in images],
        outputs=[output(name) for name in images],
    )
    dest = root / "published"
    release.export_release(save(root / "spec.json", spec), dest, artifacts=artifacts)
    return dest


def fixture():
    payload = b"codec-v1\n"
    base = pack([("usr/share/codec.dat", payload)])
    sdk = pack([("vendor/base.tar", base)])
    product = pack([("recovery/sdk.tar", sdk), ("opt/codec.dat", payload)])
    return base, sdk, product


def reasons(report):
    return {stop["reason"] for stop in report["coverage"]["stops"]}


def routes(report):
    return [[h["path"] for h in p["hops"]] for p in report["paths"]]


def test_three_images_both_directions(tmp_path):
    base, sdk, product = fixture()
    repack = pack([("usr/share/codec.dat", b"codec-v1\n")], mtime=2)
    root = bundle(tmp_path, dict(base=base, other=base, sdk=sdk, product=product, repacked=repack))
    for file in tmp_path.glob("*.tar"):
        file.unlink()
    args = ["--containment", root]
    forward = json.loads(cli(*args, "--contents-of", "product").stdout)
    backward = json.loads(cli(*args, "--containers-of", "base").stdout)
    for result in (forward, backward):
        check("bst-sbom", result)
        assert result["coverage"]["complete"] and result["result"] == "found"
        assert not result["coverage"]["scan_nested"]
        assert [len(row["hops"]) for row in result["paths"]] == [1, 2]
        for path in result["paths"]:
            for hop in path["hops"]:
                ref = hop["evidence"]
                assert ref["kind"] == "report"
                row = json.loads((root / (ref["sha256"] + ".json")).read_bytes())["files"][ref["index"]]
                assert row["path"] == hop["path"] and row["type"] == "file"
                assert result["nodes"][hop["child"]]["transport"] == {k: row[k] for k in ("sha256", "size")}
    assert routes(forward) == [["/recovery/sdk.tar"], ["/recovery/sdk.tar", "/vendor/base.tar"]]
    assert routes(backward) == [["/vendor/base.tar"], ["/vendor/base.tar", "/recovery/sdk.tar"]]
    assert backward["paths"][-1]["hops"] == forward["paths"][-1]["hops"][::-1]
    end = forward["paths"][-1]["end"]
    assert forward["nodes"][end]["outputs"] == ["base", "other"]
    assert [forward["producers"][name]["repository"] for name in forward["nodes"][end]["outputs"]] == [
        "repo/base",
        "repo/other",
    ]
    assert end in forward["same_inventory"][0]
    assert containment.query(root, "repacked", reverse=True)["result"] == "no-match-in-scope"
    target = json.loads(cli(*args, "--contents-of", "product", "--to-output", "other").stdout)
    assert routes(target) == [routes(forward)[-1]] and target["paths"][0]["stop"] == "target"


def test_repeated_destinations_and_shortest_first(tmp_path):
    base, sdk, _ = fixture()
    root = bundle(
        tmp_path,
        dict(
            base=base,
            sdk=sdk,
            product=pack(
                [
                    ("a/sdk.tar", sdk),
                    ("b", base),
                    ("c", base),
                    ("hard.tar", (tarfile.LNKTYPE, "b")),
                    ("sym.tar", (tarfile.SYMTYPE, "c")),
                ]
            ),
        ),
    )
    report = containment.query(root, "product", target="base")
    assert routes(report) == [["/b"], ["/c"], ["/a/sdk.tar", "/vendor/base.tar"]]
    assert report["coverage"]["complete"]
    bounded = containment.query(root, "product", target="base", limits=containment.Limits(paths=1))
    assert routes(bounded) == [["/b"]] and "path-limit" in reasons(bounded)
    shallow = containment.query(root, "product", limits=containment.Limits(depth=1))
    assert "depth-limit" in reasons(shallow)
    assert all(len(route) == 1 for route in routes(shallow))


def test_missing_intermediate_and_explicit_recovery(tmp_path):
    base, sdk, product = fixture()
    root = bundle(tmp_path, dict(base=base, product=product))
    args = ["--containment", root, "--containers-of", "base", "--to-output", "product"]
    before = json.loads(cli(*args).stdout)
    assert before["result"] == "unknown" and "opaque" in reasons(before)
    assert before["coverage"]["stops"][0]["path"] == "/recovery/sdk.tar"
    after = json.loads(cli(*args, "--scan-nested", "--artifact", "product", tmp_path / "product.tar").stdout)
    check("bst-sbom", after)
    assert routes(after) == [["/vendor/base.tar", "/recovery/sdk.tar"]]
    first, second = after["paths"][0]["hops"]
    assert first["evidence"] == {"kind": "scan", "sha256": identity(sdk)["sha256"], "index": 0}
    assert second["evidence"]["kind"] == "report"
    assert after["nodes"][first["parent"]]["outputs"] == []
    assert after["coverage"]["complete"]


def test_missing_report_is_partial_but_corruption_is_an_error(tmp_path):
    base, sdk, product = fixture()
    root = bundle(tmp_path, dict(base=base, sdk=sdk, product=product))
    ref = json.loads((root / "manifest.json").read_bytes())["outputs"][1]["report"]
    path = root / (ref["sha256"] + ".json")
    raw = path.read_bytes()
    path.unlink()
    assert main(["--validate-release", str(root)]) == 2
    partial = containment.query(root, "base", reverse=True)
    assert partial["result"] == "unknown" and "missing-report" in reasons(partial)
    outer = containment.query(root, "product")
    assert routes(outer) == [["/recovery/sdk.tar"]] and outer["paths"][0]["stop"] == "partial"
    recovered = containment.query(root, "base", reverse=True, artifacts=[("product", tmp_path / "product.tar")])
    assert len(routes(recovered)) == 2
    path.write_bytes(raw + b" ")
    with pytest.raises(ValueError, match="digest"):
        containment.query(root, "base")


def test_gzip_and_unnamed_tar(tmp_path):
    base, sdk, _ = fixture()
    product = pack([("file.dat", gzip.compress(sdk))])
    root = bundle(tmp_path, dict(base=base, product=product))
    result = containment.query(root, "product", target="base", artifacts=[("product", tmp_path / "product.tar")])
    assert routes(result) == [["/file.dat", "/vendor/base.tar"]]
    assert result["coverage"]["expanded_bytes"] >= len(product) + len(sdk)


@pytest.mark.parametrize(
    "reason,data",
    [
        ("truncated", pack([("x", b"a")])[:1024]),
        ("opaque", b"bad" * 512),
        ("unsupported", b"PK\x03\x04"),
        ("unsupported", gzip.compress(b"x") + gzip.compress(b"y")),
        ("truncated", gzip.compress(b"foo")[:-3]),
        ("opaque", pack([("../outside", b"secret")])),
        ("opaque", pack([("x", b"x"), ("x", b"y")])),
        ("opaque", pack([("escape", (tarfile.SYMTYPE, "/etc")), ("escape/passwd", b"never")])),
    ],
)
def test_bad_streams_are_incomplete(tmp_path, reason, data):
    root = bundle(tmp_path, dict(product=pack([("nested.tar", data)])))
    report = containment.query(root, "product", artifacts=[("product", tmp_path / "product.tar")])
    assert not report["paths"] and report["result"] == "unknown" and reason in reasons(report)
    check("bst-sbom", report)


@pytest.mark.parametrize(
    "kwargs,expected",
    [
        ({"depth": 1}, "depth-limit"),
        ({"entries": 3}, "entry-limit"),
        ({"expanded_bytes": 1024}, "expansion-limit"),
        ({"paths": 1}, "path-limit"),
        ({"timeout": 0}, "time-limit"),
    ],
)
def test_shared_limits(tmp_path, kwargs, expected):
    base, sdk, product = fixture()
    root = bundle(tmp_path, dict(base=base, product=pack([("a.tar", product), ("b.tar", sdk)])))
    report = containment.query(
        root,
        "product",
        target="base",
        artifacts=[("product", tmp_path / "product.tar")],
        limits=containment.Limits(**kwargs),
    )
    assert expected in reasons(report) and report["result"] != "no-match-in-scope"
    check("bst-sbom", report)


def test_expansion_is_global(tmp_path):
    compressed = gzip.compress(bytes(2**20))
    product = pack([("bomb.tar.gz", compressed)])
    root = bundle(tmp_path, dict(product=product))
    report = containment.query(
        root,
        "product",
        artifacts=[("product", tmp_path / "product.tar")],
        limits=containment.Limits(expanded_bytes=65536),
    )
    assert "expansion-limit" in reasons(report) and report["coverage"]["expanded_bytes"] <= 65536


def test_synthetic_cycle_and_byte_length():
    a, b = ("a" * 64, 100), ("b" * 64, 200)
    graph = containment.Graph(nested_tar.Limits())
    graph.nodes = {a: {"source": "report"}, b: {"source": "report"}}
    graph.members = {a: ("c" * 64, [(0, "/wrong", (b[0], 199)), (1, "/b", b)]), b: ("d" * 64, [(0, "/a", a)])}
    paths = graph.walk(a, False, None)
    assert routes({"paths": paths}) == [["/b"]]
    assert graph.stops == [{"reason": "cycle", "node": containment.ref(b), "path": "/a"}]


def test_cli_guards(tmp_path, capsys):
    base, sdk, _ = fixture()
    root = bundle(tmp_path, dict(base=base, sdk=sdk))
    args = ["--containment", str(root), "--containers-of", "base"]
    wrong = ["--artifact", "sdk", str(tmp_path / "base.tar")]
    for extra in (
        wrong,
        ["--scan-nested"],
        ["--scan-nested", *wrong],
        ["--to-output", "unknown"],
        ["--max-paths", "1001"],
        ["--file", "/x"],
        ["--expect-manifest", "0" * 64],
        ["--format", "spdx-json"],
    ):
        assert main(args + extra) == 2
        assert not capsys.readouterr().out
    assert main(["--validate-release", str(root), "--max-depth", "2"]) == 2
    assert main(args) == 0
    assert "base inside sdk" in capsys.readouterr().out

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
"""Independent releases, including identical transports with unrelated owners."""

import copy
import json

import pytest

from bst_tools.tree import release, release_scope, release_search
from bst_tools.tree.nested_tar import Limits
from bst_tools.tree.sbom_cli import main

from .test_containment import pack
from .test_contracts import check
from .test_release import build, cli, identity, output, save
from .test_trace import RECORDS


def witness(root, operation="read", **changes):
    rows = copy.deepcopy(RECORDS)
    rows[0]["observer"] = "file-access"
    rows[5]["operation"] = operation
    rows[5].update(changes)
    path = root / "task.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return path


def publish(
    root,
    name,
    repo,
    data,
    *,
    inputs=(),
    files=(),
    traces=(),
    attachments=(),
    variant="arm64",
    rev="a",
    release_id=None,
    metadata=None,
    cas_tree=...,
):
    image = root / (name + ".tar")
    image.write_bytes(data)
    job = dict(build("job-img", repo, variant), revision=rev * 40, run="example", attempt=1)
    if metadata is not None:
        job.pop("tools", None)
        job.update(metadata)
    artifact = dict(output("img"), element="app.bst", key="a" * 64)
    if cas_tree is None:
        del artifact["cas_tree"]
    elif cas_tree is not ...:
        artifact["cas_tree"] = cas_tree
    spec = save(
        root / (name + ".json"),
        {
            "format_version": 1,
            "release": release_id or name + "-1",
            "builds": [job],
            "outputs": [artifact],
            "inputs": list(inputs),
        },
    )
    dest = root / name
    manifest, digest = release.export_release(
        spec, dest, artifacts=[("img", image)], inputs=files, traces=traces, attachments=attachments
    )
    check("bst-sbom", manifest)
    return digest


def declaration(repo, upstream, data, kind="vendor", rev="a", **extra):
    return dict(
        id="dep",
        build="job-img",
        repository=repo,
        revision=rev * 40 if rev else None,
        kind=kind,
        declaration="elements/" + kind + ".bst",
        line=7,
        release=upstream + "-1",
        output="img",
        expected=identity(data),
        **extra,
    )


@pytest.fixture
def releases(tmp_path):
    root = tmp_path
    base = pack([("usr/share/data", b"data")])
    sdk = pack([("vendor/image.tar", base), ("backup.tar", base)])
    product = pack([("recovery/sdk.tar", sdk), ("loose", b"data")])
    a = publish(root, "base", "platform/base", base)
    publish(root, "mirror", "unrelated/base", base)
    dep = declaration("platform/base", "base", base, "junction", manifest_sha256=a, architecture="arm64")
    b = publish(root, "sdk", "sdk/build", sdk, inputs=[dep], files=[("dep", root / "base.tar")], rev="b")
    imported = declaration("sdk/build", "sdk", sdk, "archive", rev="b", manifest_sha256=b)
    publish(root, "device", "product/device", product, inputs=[imported], files=[("dep", root / "sdk.tar")], rev="c")
    staged = dict(output="img", **{k: RECORDS[2][k] for k in ("artifact", "provider")}, path=RECORDS[5]["path"])
    test = declaration("platform/base", "base", base, "vcs", staged=staged, ref="tags/v1")
    publish(
        root,
        "qa",
        "qa/tests",
        pack([("results", b"pass")]),
        inputs=[test],
        files=[("dep", root / "base.tar")],
        traces=[("dep", witness(root))],
        rev="d",
    )
    other = declaration("unrelated/base", "mirror", base)
    publish(
        root, "other", "other/build", pack([("copy.tar", base)]), inputs=[other], files=[("dep", root / "base.tar")]
    )
    bundles = [(name, root / name) for name in ("base", "sdk", "device", "qa", "mirror", "other")]
    return save(root / "scope.json", release_scope.make_scope(bundles)), bundles


def flags(bundles):
    return [s for name, directory in bundles for s in ("--bundle", name, str(directory))]


def results(report):
    return {m["output"]: m["paths"] for m in report["matches"]}


def reasons(report):
    return {g["reason"] for g in report["coverage"]["gaps"]}


def test_pinned_search_and_reverse_path(releases, tmp_path):
    scope, bundles = releases
    pins = json.loads(cli("--make-scope", *flags(bundles)).stdout)
    check("bst-sbom", pins)
    assert str(tmp_path) not in json.dumps(pins)
    args = ["--release-scope", str(scope), *flags(bundles)]
    search = ["--source-revision", "platform/base", "a" * 40]
    for tar in tmp_path.glob("*.tar"):
        tar.unlink()
    (tmp_path / "task.jsonl").unlink()
    report = json.loads(cli(*args, *search).stdout)
    check("bst-sbom", report)
    assert report["coverage"]["complete"]
    assert report["starts"] == ["base:img"]
    assert report["inputs"]["qa:dep"]["use"]["operation"] == "read"
    assert report["outputs"]["device:img"]["revision"] == "c" * 40
    assert report["inputs"]["sdk:dep"]["line"] == 7
    assert list(report["alternatives"].values()) == [["base:img", "mirror:img"]]
    assert set(results(report)) == {"sdk:img", "device:img", "qa:img", "other:img"}
    verified = json.loads(cli(*args, *search, "--relation", "verified").stdout)
    assert set(results(verified)) == {"sdk:img", "device:img", "qa:img"}
    assert [h["input"] for h in results(verified)["device:img"][0]] == ["sdk:dep", "device:dep"]
    used = json.loads(cli(*args, *search, "--relation", "build-use").stdout)
    assert set(results(used)) == {"qa:img"}
    assert "use-unknown" in reasons(used)
    contained = json.loads(cli(*args, "--output", "base:img", "--relation", "contained").stdout)
    assert "qa:img" not in results(contained)
    assert [h["relations"] for h in results(contained)["other:img"][0]] == [["contained"]]
    assert len(results(contained)["device:img"]) == 2
    back = json.loads(cli(*args, "--output", "device:img", "--destination", "/recovery/sdk.tar").stdout)
    check("bst-sbom", back)
    assert results(back)["base:img"][0][-1]["verified_input"] == "sdk:dep"
    assert results(back)["mirror:img"][0][-1]["verified_input"] is None
    assert set(results(back)) == {"base:img", "sdk:img", "mirror:img"}
    assert [h["path"] for h in results(back)["base:img"][1]] == ["/recovery/sdk.tar", "/vendor/image.tar"]
    origin = json.loads(cli(*args, "--output", "device:img", "--upstream", "--relation", "verified").stdout)
    assert set(results(origin)) == {"sdk:img", "base:img"}
    assert origin["outputs"]["base:img"]["revision"] == "a" * 40
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git/HEAD").write_text("f" * 40)
    assert report == json.loads(cli(*args, *search).stdout)


def test_selectors_and_limits(releases):
    report = release_search.query(*releases, element="app.bst")
    assert len(report["starts"]) == 6
    assert release_search.query(*releases, from_release="sdk")["starts"] == ["sdk:img"]
    digest = report["outputs"]["base:img"]["transport"]["sha256"]
    assert release_search.query(*releases, digest=digest)["starts"] == ["base:img", "mirror:img"]
    assert release_search.query(*releases, digest="0" * 64)["result"] == "no-match-in-scope"
    loose = release_search.query(*releases, destination="/loose")
    assert loose["result"] == "unknown" and "no-output-for-member" in reasons(loose)
    for limits, gap in (
        (Limits(paths=1), "path-limit"),
        (Limits(depth=1), "depth-limit"),
        (Limits(entries=1), "entry-limit"),
    ):
        result = release_search.query(*releases, output="base:img", limits=limits, relation="contained")
        assert gap in reasons(result) and not result["coverage"]["complete"]
        check("bst-sbom", result)


def test_missing_moving_and_unverified_are_distinct(releases, tmp_path):
    path, bundles = releases
    data = (tmp_path / "base.tar").read_bytes()
    tag = declaration("platform/base", "base", data, "vcs", rev=None, ref="tags/latest")
    other = dict(tag, id="fixed", revision="a" * 40, ref="tags/stable")
    mismatch = dict(other, id="wrong", architecture="x86_64")
    publish(tmp_path, "tag", "tag/repo", pack([("tool", b"binary")]), inputs=[tag, other, mismatch])
    bundles.append(("tag", tmp_path / "tag"))
    save(path, release_scope.make_scope(bundles))
    supplied = [b for b in bundles if b[0] != "qa"]
    result = release_search.query(path, supplied, output="base:img", relation="declared")
    assert {"missing-repository", "moving-ref", "variant-mismatch"} <= reasons(result)
    assert result["coverage"]["counts"]["missing"] == 1
    assert result["inputs"]["tag:dep"]["source"] is None
    assert results(result)["tag:img"][0][0]["input"] == "tag:fixed"
    verified = release_search.query(path, supplied, output="base:img", relation="verified")
    assert "tag:img" not in results(verified) and "unverified-input" in reasons(verified)
    assert release_search.query(path, supplied, output="qa:img")["result"] == "unknown"
    check("bst-sbom", result)


@pytest.mark.parametrize(
    "error",
    [
        "duplicate-manifest",
        "stale-manifest",
        "variant-mismatch",
        "revision-mismatch",
        "missing-report",
        "invalid-bundle",
        "stale-report",
        "output-mismatch",
    ],
)
def test_collection_failures(releases, error):
    path, bundles = releases
    scope = json.loads(path.read_text())
    item = scope["bundles"][1]
    (report,) = (path.parent / "sdk").glob("?" * 64 + ".json")
    if error == "missing-report":
        report.unlink()
    if error == "invalid-bundle":
        (path.parent / "sdk" / "extraneous").touch()
    if error == "stale-report":
        report.write_bytes(report.read_bytes() + b" ")
    if error == "duplicate-manifest":
        scope["bundles"].append(dict(item, id="duplicate"))
        bundles.append(("duplicate", path.parent / "sdk"))
    if error == "variant-mismatch":
        item["outputs"][0]["configuration"] = "debug"
    if error == "output-mismatch":
        item["outputs"][0]["id"] = "other"
    if error == "revision-mismatch":
        item["outputs"][0]["revision"] = "0" * 40
    if error == "stale-manifest":
        item["manifest_sha256"] = "0" * 64
    result = release_search.query(save(path, scope), bundles, output="base:img", relation="contained")
    assert error in reasons(result)
    assert result["result"] == "found" and not result["coverage"]["complete"]
    if error != "duplicate-manifest":
        assert "device:img" not in results(result)
    check("bst-sbom", result)


def test_trace_binding_and_bad_arguments(releases, tmp_path, capsys):
    path, bundles = releases
    journal = tmp_path / "task.jsonl"
    release.validate_release(tmp_path / "qa", traces=[("dep", journal)])
    cli("--validate-release", str(tmp_path / "qa"), "--input-trace", "dep", str(journal))
    for index, changes in ((0, {"run_id": "other"}), (6, {"status": "failed"}), (7, {"dropped": 1})):
        rows = [json.loads(line) for line in witness(tmp_path).read_text().splitlines()]
        rows[index].update(changes)
        journal.write_text("".join(json.dumps(r) + "\n" for r in rows))
        with pytest.raises(ValueError, match="trace"):
            release.validate_release(tmp_path / "qa", traces=[("dep", journal)])
    for op, changes in (("openat", {}), ("read", {"path": "/wrong"})):
        with pytest.raises(ValueError):
            release.validate_release(tmp_path / "qa", traces=[("dep", witness(tmp_path, op, **changes))])
    for invalid in (
        [],
        ["--output", "unknown"],
        ["--digest", "bad"],
        ["--destination", "../escape"],
        ["--output", "base:img", "--artifact", "x", "missing"],
        ["--bundle", "sdk", "duplicate", "--output", "base:img"],
    ):
        assert main(["--release-scope", str(path), *flags(bundles), *invalid]) == 2
        assert not capsys.readouterr().out
    assert main(["--make-scope", "--bundle", "a", str(tmp_path / "qa"), "--bundle", "b", str(tmp_path / "qa")]) == 2
    assert main(["--release-scope", str(path), *flags(bundles), "--output", "base:img"]) == 0
    text = capsys.readouterr().out
    assert "product/device" in text and "vendor/image.tar" in text and "build-use" in text


def test_cycle_and_timeout(tmp_path):
    a, b = pack([("a", b"a")]), pack([("b", b"b")])
    publish(tmp_path, "a", "first", a, inputs=[declaration("second", "b", b)])
    publish(tmp_path, "b", "second", b, inputs=[declaration("first", "a", a)])
    bundles = [(name, tmp_path / name) for name in ("a", "b")]
    path = save(tmp_path / "scope.json", release_scope.make_scope(bundles))
    result = release_search.query(path, bundles, output="a:img", relation="declared")
    assert set(results(result)) == {"b:img"}
    assert reasons(result) == {"cycle"}
    timed = release_search.query(path, bundles, output="a:img", relation="declared", limits=Limits(timeout=0))
    assert timed["result"] == "unknown"
    assert timed["inputs"]["b:dep"]["resolution"] == "time-limit"


def test_variant_selection_and_ambiguous_inputs(tmp_path):
    data = pack([("README", b"same bytes")])
    publish(tmp_path, "base", "base", data)
    publish(tmp_path, "other", "base", data, variant="x86_64", release_id="base-1")
    dep = declaration("base", "base", data)
    inputs = [dep, dict(dep, id="pin", architecture="arm64"), dict(dep, id="stale", manifest_sha256="0" * 64)]
    publish(tmp_path, "app", "app", pack([("app", b"exe")]), inputs=inputs)
    bundles = [(name, tmp_path / name) for name in ("base", "other", "app")]
    path = save(tmp_path / "scope.json", release_scope.make_scope(bundles))
    result = release_search.query(path, bundles, output="app:img", upstream=True, relation="declared")
    assert reasons(result) == {"ambiguous-output", "stale-reference"}
    assert set(results(result)) == {"base:img"}
    assert results(result)["base:img"][0][0]["input"] == "app:pin"


@pytest.mark.parametrize("wrong", ["f" * 64 + "/10", identity(b"files tree")["sha256"] + "/11"])
def test_trace_tree_conflict_blocks_publication_and_revalidation(tmp_path, wrong):
    data = pack([("lib.h", b"header")])
    source = tmp_path / "source.tar"
    source.write_bytes(data)
    staged = {"output": "img", "path": RECORDS[5]["path"], **{k: RECORDS[2][k] for k in ("artifact", "provider")}}
    dep = declaration("src", "src", data, staged=staged)
    journal = witness(tmp_path)
    rows = [json.loads(line) for line in journal.read_text().splitlines()]

    def set_tree(tree):
        rows[6]["digest"] = tree
        journal.write_text("".join(json.dumps(row) + "\n" for row in rows))

    def export(name):
        publish(tmp_path, name, "app", data, inputs=[dep], files=[("dep", source)], traces=[("dep", journal)])

    set_tree(identity(b"files tree")["sha256"] + "/10")
    export("valid")
    release.validate_release(tmp_path / "valid", traces=[("dep", journal)])
    set_tree(wrong)
    with pytest.raises(ValueError, match="output-tree-mismatch"):
        export("conflict")
    assert not (tmp_path / "conflict").exists()
    with pytest.raises(ValueError, match="output-tree-mismatch"):
        release.validate_release(tmp_path / "valid", traces=[("dep", journal)])

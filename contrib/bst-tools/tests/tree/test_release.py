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
"""Portable native inventories bind byte identities without assuming a unique producer."""

import hashlib
import io
import json
from pathlib import Path
import subprocess
import tarfile

import pytest

from bst_tools.tree import release
from bst_tools.tree.sbom import analyze
from bst_tools.tree.sbom_cli import main
from .test_contracts import check


def identity(data):
    return {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def pack(path, mtime=1, payload=b"installed"):
    with tarfile.open(path, "w") as archive:
        entry = tarfile.TarInfo("usr/bin/player")
        entry.size = len(payload)
        entry.mtime = mtime
        archive.addfile(entry, io.BytesIO(payload))
    return path


def save(path, data):
    path.write_text(json.dumps(data))
    return path


def build(name, repo, arch):
    return dict(
        id=name,
        repository=repo,
        revision="a" * 40,
        source="sdk/build",
        source_state="clean",
        producer="buildstream",
        architecture=arch,
        configuration="release",
        run="job-17",
        attempt=2,
        tools=[{"name": "clang", "version": "22.1.3"}],
    )


def output(name):
    return dict(
        id=name,
        build="job-" + name,
        slot="rootfs",
        element="base.bst:image.bst",
        key="c" * 64,
        cas_tree=identity(b"files tree"),
    )


@pytest.fixture
def project(tmp_path):
    pack(tmp_path / "image.tar")
    return dict(
        format_version=1,
        release="device-1",
        builds=[build("job-base", "platform/base", "arm64")],
        outputs=[output("base")],
    )


def cli(*args):
    return subprocess.run(["bst-sbom", *args, "--json"], text=True, capture_output=True, timeout=15, check=True)


def test_portable_release(project, tmp_path):
    image = tmp_path / "image.tar"
    repacked = pack(tmp_path / "repacked.tar", mtime=23)
    project["builds"] += [build("job-fork", "partner/base", "arm64"), build("job-x86", "platform/base", "x86_64")]
    project["outputs"] += [output("fork"), output("x86")]
    spec = save(tmp_path / "spec.json", project)
    target = tmp_path / "release"
    args = ["--artifact", "base", image, "--artifact", "fork", image, "--artifact", "x86", repacked]
    result = cli("--export-release", spec, target, *args)
    assert result.stdout.encode() == (target / "manifest.json").read_bytes()
    manifest = json.loads(result.stdout)
    assert manifest["provenance"] == "manual" and manifest["builds"] == project["builds"]
    check("bst-sbom", manifest)
    first, fork, x86 = manifest["outputs"]
    assert first["report"] == fork["report"] != x86["report"]
    assert first["transport"] == fork["transport"] == identity(image.read_bytes())
    assert x86["transport"] == identity(repacked.read_bytes()) != first["transport"]
    assert first["inventory_sha256"] == fork["inventory_sha256"] == x86["inventory_sha256"]
    assert first["cas_tree"] == identity(b"files tree")
    assert len(list(target.glob("?" * 64 + ".json"))) == 2
    pin = identity((target / "manifest.json").read_bytes())["sha256"]
    assert (target / "manifest.sha256").read_text() == pin + "\n"
    assert cli("--validate-release", target, "--expect-manifest", pin, *args).stdout == result.stdout
    report_path = target / (first["report"]["sha256"] + ".json")
    raw = report_path.read_bytes()
    assert first["report"] == {**identity(raw), "binding": "generated", "format_version": 1}
    native = json.loads(raw)
    check("bst-sbom", native)
    assert native == {**analyze(image), "transport": first["transport"]}
    assert native["files"][0]["sha256"] == identity(b"installed")["sha256"]
    assert native["files"][0]["size"] == len(b"installed")
    assert json.loads(cli("--report", "base", report_path, "--file", "/usr/bin/player").stdout)["images"][0]["matches"]
    assert str(tmp_path) not in result.stdout
    assert main(["--validate-release", str(target), "--artifact", "base", str(repacked)]) == 2
    assert main(["--validate-release", str(target), "--expect-manifest", "0" * 64]) == 2
    for path in (image, repacked, spec):
        path.unlink()
    moved = target.rename(tmp_path / "moved")
    assert cli("--validate-release", moved, "--expect-manifest", pin).stdout == result.stdout


def export(project, root, **kwargs):
    return release.export_release(
        save(root / "spec.json", project), root / "release", artifacts=[("base", root / "image.tar")], **kwargs
    )


def test_manual_inputs_and_external_report(project, tmp_path):
    producer = project["builds"][0]
    producer.update(producer="make", revision=None, source_state="unknown")
    project["outputs"] = [dict(id="base", build=producer["id"], slot="sdk")]
    data = b"fetched bytes"
    (tmp_path / "file").write_bytes(data)
    declaration = dict(
        build=producer["id"],
        declaration="vendor/manifest.json",
        repository="upstream/base",
        revision="f" * 64,
        release="v1",
        expected=identity(data),
    )
    project["inputs"] = [dict(id=name, **declaration) for name in ("yes", "unknown")]
    # Local-only data from an external report must never be copied into a public record.
    original = analyze(tmp_path / "image.tar")
    original["private"] = {"env": {"token": "PRIVATE"}}
    path = save(tmp_path / "old.json", original)
    args = dict(inputs=[("yes", tmp_path / "file")], attachments=[("base", path)])
    manifest, pin = export(project, tmp_path, **args)
    check("bst-sbom", manifest)
    observed, unknown = manifest["inputs"]
    assert observed["status"] == "matched" and observed["observed"] == identity(data)
    assert unknown["status"] == "unverified" and "observed" not in unknown
    assert manifest["outputs"][0]["attachment"] == {
        **identity(path.read_bytes()),
        "format_version": 1,
        "binding": "inventory-only",
    }
    bundle = tmp_path / "release"
    assert all(b"PRIVATE" not in file.read_bytes() for file in bundle.iterdir())
    assert release.validate_release(bundle, **args) == (manifest, pin)
    assert json.loads(cli("--report", "legacy", path, "--file", "/usr/bin/player").stdout)["query"] == "sbom-search"
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(ValueError, match="stale report"):
        release.validate_release(bundle, **args)
    (tmp_path / "file").write_bytes(b"other")
    with pytest.raises(ValueError, match="input digest"):
        release.validate_release(bundle, inputs=args["inputs"])


@pytest.mark.parametrize(
    "kind",
    [
        "report",
        "missing",
        "extra",
        "symlink",
        "checksum",
        "digest",
        "size",
        "inventory",
        "transport",
        "key",
        "path",
        "query",
        "env",
        "version",
        "duplicate",
        "unknown",
        "slot",
    ],
)
def test_broken_bindings(project, tmp_path, kind):
    manifest, _ = export(project, tmp_path)
    root = tmp_path / "release"
    row = manifest["outputs"][0]
    report = root / (row["report"]["sha256"] + ".json")
    if kind == "report":
        report.write_bytes(report.read_bytes() + b"\n")
    elif kind == "missing":
        report.unlink()
    elif kind == "extra":
        (root / "token").write_text("PRIVATE")
    elif kind == "symlink":
        report.symlink_to(report.rename(tmp_path / "elsewhere"))
    elif kind == "checksum":
        (root / "manifest.json").write_bytes((root / "manifest.json").read_bytes() + b" ")
    else:
        if kind == "digest":
            row["report"]["sha256"] = "../elsewhere"
        elif kind == "size":
            row["report"]["size"] += 1
        elif kind == "inventory":
            row["inventory_sha256"] = "0" * 64
        elif kind == "transport":
            row["transport"]["size"] += 1
        elif kind == "key":
            row["key"] = "abc"
        elif kind == "path":
            row["report"]["path"] = "/etc/passwd"
        elif kind == "query":
            manifest["query"] = "sbom"
        elif kind == "env":
            manifest["builds"][0]["environment"] = {"TOKEN": "PRIVATE"}
        elif kind == "version":
            manifest["format_version"] = True
        elif kind == "duplicate":
            manifest["outputs"].append(dict(row, slot="other"))
        elif kind == "unknown":
            row["build"] = "missing"
        else:
            manifest["outputs"].append(dict(row, id="other"))
        raw = release.encode_record(manifest)
        (root / "manifest.json").write_bytes(raw)
        (root / "manifest.sha256").write_text(identity(raw)["sha256"] + "\n")
    with pytest.raises((OSError, ValueError)):
        release.validate_release(root)


@pytest.mark.parametrize(
    "key,bad",
    [
        ("repository", "https://user:PRIVATE@host/p"),
        ("source", "../config"),
        ("source", "/absolute"),
        ("configuration", "CC=clang -O3"),
        ("run", "run\nPRIVATE"),
        ("revision", "tag"),
        ("command", "make all"),
        ("attempt", True),
        ("tools", {"TOKEN": "PRIVATE"}),
        ("tools", [{"name": "cc", "version": "1", "env": {}}]),
    ],
)
def test_closed_spec(project, tmp_path, key, bad):
    project["builds"][0][key] = bad
    with pytest.raises(ValueError):
        export(project, tmp_path)
    assert not (tmp_path / "release").exists()


def test_failed_export_never_publishes(project, tmp_path, monkeypatch):
    image = tmp_path / "image.tar"
    prior = save(tmp_path / "old.json", analyze(pack(tmp_path / "other.tar", payload=b"other")))
    with pytest.raises(ValueError, match="inventory mismatch"):
        export(project, tmp_path, attachments=[("base", prior)])
    legacy = analyze(image)
    legacy["transport"] = identity(pack(tmp_path / "repacked.tar", mtime=2).read_bytes())
    with pytest.raises(ValueError, match="transport mismatch"):
        export(project, tmp_path, attachments=[("base", save(prior, legacy))])
    original = release._write

    def fail(path, data):
        if path.name == "manifest.sha256":
            raise OSError("no space")
        original(path, data)

    with monkeypatch.context() as patch:
        patch.setattr(release, "_write", fail)
        with pytest.raises(OSError, match="no space"):
            export(project, tmp_path)
    assert not list(tmp_path.glob(".bst-release-*")) and not (tmp_path / "release").exists()
    existing = export(project, tmp_path)
    with pytest.raises(ValueError, match="already exists"):
        export(project, tmp_path)
    assert release.validate_release(tmp_path / "release") == existing


def test_bad_cli_and_budget(project, tmp_path, monkeypatch, capsys):
    spec = str(save(tmp_path / "spec.json", project))
    image = str(tmp_path / "image.tar")
    root = str(tmp_path / "release")
    export_args = ["--export-release", spec, root]
    binding = ["--artifact", "base", image]
    for args in (
        export_args,
        [*export_args, *binding, *binding],
        [*export_args, *binding, "--file", "/a"],
        [*export_args, *binding, "--format", "spdx-json"],
        [*export_args, *binding, "--expect-manifest", "a" * 64],
        [*export_args, *binding, "--artifact", "bad", image],
        ["--image", image, *binding],
    ):
        assert main([*args]) == 2
        assert not capsys.readouterr().out
    monkeypatch.setattr("bst_tools.core.json_input.BATCH_LIMIT", 500)
    assert main([*export_args, *binding]) == 2
    assert "limit" in capsys.readouterr().err and not Path(root).exists()


def test_release_with_links_and_duplicate_refs(project, tmp_path):
    image = tmp_path / "image.tar"
    with tarfile.open(image, "w") as archive:
        archive.addfile(tarfile.TarInfo("usr/bin/player"))
        for name, kind in [("hard", tarfile.LNKTYPE), ("sym", tarfile.SYMTYPE)]:
            link = tarfile.TarInfo(name)
            link.type = kind
            link.linkname = "usr/bin/player"
            archive.addfile(link)
    project["outputs"].append(dict(output("base"), id="copy", slot="backup"))
    one = tmp_path / "one"
    manifest, _ = release.export_release(
        save(tmp_path / "spec.json", project), one, artifacts=[("base", image), ("copy", image)]
    )
    ref = manifest["outputs"][0]["report"]
    report = one / (ref["sha256"] + ".json")
    assert {row["type"] for row in json.loads(report.read_bytes())["files"]} == {"file", "hardlink", "symlink"}
    attached, _ = release.export_release(
        tmp_path / "spec.json",
        tmp_path / "two",
        artifacts=[("base", image), ("copy", image)],
        attachments=[("base", report)],
    )
    assert attached["outputs"][0]["attachment"]["binding"] == "declared-transport"
    manifest["outputs"][1]["report"]["size"] += 1
    raw = release.encode_record(manifest)
    (one / "manifest.json").write_bytes(raw)
    (one / "manifest.sha256").write_text(identity(raw)["sha256"] + "\n")
    with pytest.raises(ValueError, match="inconsistent output"):
        release.validate_release(one)


def test_closed_generated_inventory(project, tmp_path):
    manifest, _ = export(project, tmp_path)
    root = tmp_path / "release"
    ref = manifest["outputs"][0]["report"]
    report = root / (ref["sha256"] + ".json")
    data = json.loads(report.read_bytes())
    data["files"][0]["metadata"] = {"env": "PRIVATE"}
    raw = release.encode_record(data)
    ref.update(identity(raw))
    report.unlink()
    (root / (ref["sha256"] + ".json")).write_bytes(raw)
    raw = release.encode_record(manifest)
    (root / "manifest.json").write_bytes(raw)
    (root / "manifest.sha256").write_text(identity(raw)["sha256"] + "\n")
    with pytest.raises(ValueError, match="unexpected field"):
        release.validate_release(root)


def test_capture_changed_archive(project, tmp_path, monkeypatch):
    scan = release.Archive.scan

    def replace_after_scan(archive, **options):
        result = scan(archive, **options)
        pack(archive.path, mtime=99)
        return result

    monkeypatch.setattr(release.Archive, "scan", replace_after_scan)
    with pytest.raises(ValueError, match="changed during capture"):
        export(project, tmp_path)
    assert not (tmp_path / "release").exists()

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
"""Image differences, baseline checks and the SPDX projection."""

import copy
import hashlib
import io
import json
import tarfile

import pytest
from . import test_sbom
from .test_contracts import check
from .test_sbom import dependency, stream

from bst_tools.tree.sbom import analyze
from bst_tools.tree.sbom_cli import main
from bst_tools.tree.sbom_diff import compare, read_baseline

evidence = test_sbom.evidence


def test_spdx_projection(evidence, tmp_path, capsys, monkeypatch):
    image, report, _, _ = evidence
    elf = tmp_path / "elf.json"
    elf.write_text(json.dumps(report))
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "1700000000")
    args = ["--image", str(image), "--format", "spdx-json"]

    def export(*extra):
        assert main([*args, *extra]) == 0
        return json.loads(capsys.readouterr().out)

    doc = export("--elf", str(elf))
    assert doc == export("--elf", str(elf))
    assert doc["spdxVersion"] == "SPDX-2.3" and doc["dataLicense"] == "CC0-1.0"
    assert doc["creationInfo"]["created"] == "2023-11-14T22:13:20Z"
    assert analyze(image)["inventory_sha256"] in doc["name"]
    simple = export()
    assert simple["files"] == doc["files"] and simple["documentNamespace"] != doc["documentNamespace"]
    ids = {row["fileName"]: row["SPDXID"] for row in doc["files"]}
    assert set(ids) == {"./usr/bin/player", "./usr/lib/libmedia.so", "./usr/lib/plugin.so"}
    assert len(set(ids.values())) == 3
    (edge,) = [row for row in doc["relationships"] if row["relationshipType"] == "DEPENDS_ON"]
    assert edge["spdxElementId"] == ids["./usr/bin/player"]
    assert edge["relatedSpdxElement"] == ids["./usr/lib/libmedia.so"]
    assert "#/requirements/0" in edge["comment"]
    hashes = []
    with tarfile.open(image) as archive:
        for entry in doc["files"]:
            content = archive.extractfile(entry["fileName"][2:]).read()
            hashes.append(hashlib.sha1(content, usedforsecurity=False).hexdigest())
            assert {c["algorithm"]: c["checksumValue"] for c in entry["checksums"]} == {
                "SHA1": hashes[-1],
                "SHA256": hashlib.sha256(content).hexdigest(),
            }
    verification = hashlib.sha1("".join(sorted(hashes)).encode(), usedforsecurity=False).hexdigest()
    assert doc["packages"][0]["packageVerificationCode"]["packageVerificationCodeValue"] == verification
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "invalid")
    assert main(args) == 2 and not capsys.readouterr().out


def test_empty_and_hardlinked_spdx(tmp_path, capsys):
    tar = tmp_path / "image.tar"
    args = ["--image", str(tar), "--format", "spdx-json"]
    with tarfile.open(tar, "w"):
        pass
    assert main(args) == 0
    package = json.loads(capsys.readouterr().out)["packages"][0]
    assert not package["filesAnalyzed"] and "packageVerificationCode" not in package
    with tarfile.open(tar, "w") as archive:
        link = tarfile.TarInfo("alias")
        link.type = tarfile.LNKTYPE
        link.linkname = "real"
        archive.addfile(link)
        archive.addfile(tarfile.TarInfo("real"))
    assert main(args) == 0
    a, b = json.loads(capsys.readouterr().out)["files"]
    assert a["checksums"] == b["checksums"] and a["SPDXID"] != b["SPDXID"]
    assert all("sha1" not in row for row in analyze(tar)["files"])


def test_cli_regression_and_recovery(evidence, tmp_path, capsys):
    image, report, _, _ = evidence
    baseline = tmp_path / "base.json"
    baseline.write_text(json.dumps(analyze(image, elf=stream(report))))
    elf = tmp_path / "elf.json"
    elf.write_text(json.dumps(report))
    args = ["--image", str(image), "--elf", str(elf), "--baseline", str(baseline)]
    assert main([*args, "--check"]) == 0
    assert "persistent   1" in capsys.readouterr().out
    original = elf.read_text()
    report["contexts"][0]["dependencies"][0] = dependency(report["files"][0], status="missing")
    elf.write_text(json.dumps(report))
    assert main(args) == 0
    assert "new_unresolved" in capsys.readouterr().out
    assert main([*args, "--check", "--format", "json"]) == 1
    result = json.loads(capsys.readouterr().out)
    check("bst-sbom", result)
    changes = result["comparison"]["requirements"]
    assert changes["persistent_unresolved"] == 1
    (new,) = changes["new_unresolved"]
    assert new["needed"] == "libmedia.so" and new["before"]["path"] == "/usr/lib/libmedia.so"
    baseline.write_text(json.dumps(result))
    elf.write_text(original)
    assert main([*args, "--check", "--format", "json"]) == 0
    (fixed,) = json.loads(capsys.readouterr().out)["comparison"]["requirements"]["resolved"]
    assert fixed["after"] == new["before"]


@pytest.mark.parametrize("gap", ["partial", "no-audit", "profile", "baseline"])
def test_incomparable_is_not_clean(evidence, tmp_path, capsys, gap):
    image, report, _, _ = evidence
    baseline = tmp_path / "base.json"
    baseline.write_text(json.dumps(analyze(image, elf=stream(report) if gap != "baseline" else None)))
    if gap == "partial":
        report["coverage"]["complete"] = False
    if gap == "profile":
        report["profile"]["default_dirs"] = ["/opt"]
    elf = tmp_path / "elf.json"
    elf.write_text(json.dumps(report))
    args = ["--image", str(image), "--baseline", str(baseline), "--format", "json"]
    if gap != "no-audit":
        args += ["--elf", str(elf)]
    assert main([*args, "--check"]) == 2
    result = json.loads(capsys.readouterr().out)
    check("bst-sbom", result)
    assert result["comparison"]["gaps"] and result["comparison"]["requirements"] is None
    assert main(args) == 0


def test_inventory_and_provider_changes(evidence, tmp_path):
    image, report, _, _ = evidence
    before = analyze(image, elf=stream(report))
    changed = tmp_path / "changed.tar"
    with tarfile.open(image) as old, tarfile.open(changed, "w") as tar:
        for entry in old:
            if entry.name.endswith("plugin.so"):
                continue
            if entry.name.endswith("libmedia.so"):
                content = b"\x7fELFupdated"
                report["files"][1]["sha256"] = hashlib.sha256(content).hexdigest()
                entry.size = len(content)
                tar.addfile(entry, io.BytesIO(content))
            else:
                tar.addfile(entry, old.extractfile(entry) if entry.isfile() else None)
        tar.addfile(tarfile.TarInfo("new"))
    report["files"].pop()
    report["contexts"].pop()
    after = analyze(changed, elf=stream(report))
    diff = compare(before, after)
    check("bst-sbom", dict(after, comparison=diff))
    assert diff["added"] == ["/new"] and diff["removed"] == ["/usr/lib/plugin.so"]
    assert [r["path"] for r in diff["modified"]] == ["/usr/lib/libmedia.so"]
    (row,) = diff["requirements"]["changed_providers"]
    assert row["before"]["sha256"] != row["after"]["sha256"]
    assert not diff["requirements"]["new_unresolved"]


def test_requirement_identity_includes_root_and_rpath(evidence):
    image, report, _, _ = evidence
    before = analyze(image, elf=stream(report))
    after = copy.deepcopy(before)
    after["requirements"][1]["inherited_rpath"] = ["/private"]
    changes = compare(before, after)["requirements"]
    assert len(changes["removed_unresolved"]) == len(changes["new_unresolved"]) == 1
    assert not changes["resolved"]
    after["requirements"][1]["root"] = "/usr/lib/plugin.so"
    after["requirements"][1]["inherited_rpath"] = []
    assert compare(before, after)["requirements"]["new_unresolved"]


@pytest.mark.parametrize("error", ["version", "digest", "duplicate", "count", "root", "missing", "provider", "shape"])
def test_bad_baseline(evidence, error):
    image, report, _, _ = evidence
    base = analyze(image, elf=stream(report))
    if error == "version":
        base["format_version"] = True
    elif error == "digest":
        base["files"][1]["mode"] += 1
    elif error == "duplicate":
        base["files"].append(base["files"][0])
    elif error == "count":
        base["coverage"]["unresolved"] = 0
    elif error == "root":
        base["requirements"][0]["root"] = "/absent"
    elif error == "missing":
        base["requirements"].pop(0)
    elif error == "provider":
        base["requirements"][0]["candidates"] = []
    else:
        base = []
    with pytest.raises(ValueError):
        read_baseline(stream(base))


def test_rebuild_keeps_known_finding_and_detects_new_name(evidence):
    image, report, _, _ = evidence
    before = analyze(image, elf=stream(report))
    after = copy.deepcopy(before)
    after["files"][1]["sha256"] = "a" * 64
    after["requirements"].append(dict(after["requirements"][1], needed="new.so"))
    changes = compare(before, after)["requirements"]
    assert changes["persistent_unresolved"] == 1
    (new,) = changes["new_unresolved"]
    assert new["needed"] == "new.so" and new["before"] is None


def test_duplicate_json_keys_rejected(evidence):
    image, report, _, _ = evidence
    data = json.dumps(analyze(image, elf=stream(report)))
    with pytest.raises(ValueError):
        read_baseline(io.BytesIO(('{"format_version":2,' + data[1:]).encode()))


def test_invalid_cli_combinations(evidence, capsys):
    image, *_ = evidence
    for extra in (["--check"], ["--format", "spdx-json", "--file", "/lib"], ["--baseline", str(image)]):
        assert main(["--image", str(image), *extra]) == 2
        output = capsys.readouterr()
        assert output.err and not output.out

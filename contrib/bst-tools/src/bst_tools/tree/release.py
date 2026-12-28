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
"""Generate and validate content-addressed, offline release directories."""

import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import stat
import tempfile

from bst_tools.core.json_input import Budget, DOCUMENT_LIMIT, bounded, decode

from .release_records import fields, require, validate_records
from .sbom import analyze
from .sbom_diff import read_baseline


def encode_record(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()


def _identity(data):
    return {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def _open(path, directory=None):
    # Bundle names are constants or derived from validated lowercase digests.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise ValueError("Expected a regular release file")
    return os.fdopen(fd, "rb")


def _bytes(path):
    digest = hashlib.sha256()
    size = 0
    with _open(path) as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
            size += len(chunk)
    return {"sha256": digest.hexdigest(), "size": size}


def _stamp(path):
    info = os.stat(path, follow_symlinks=False)
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _capture(path):
    before = _stamp(path)
    transport = _bytes(path)
    report = analyze(path)
    require(before == _stamp(path), "archive changed during capture")
    report["transport"] = transport
    raw = encode_record(report)
    require(len(raw) <= DOCUMENT_LIMIT, "generated inventory exceeds document limit")
    return {
        "media_type": "application/x-tar",
        "transport": transport,
        "inventory_sha256": report["inventory_sha256"],
        "report": {**_identity(raw), "format_version": 1, "binding": "generated"},
    }, raw


def _attachment(path, output, budget):
    # Keep private analysis local. Record the original wire bytes before
    # read_baseline normalizes any optional legacy fields.
    with _open(path) as stream:
        raw = bounded(stream, budget)
    data = read_baseline(io.BytesIO(raw))
    require(data["inventory_sha256"] == output["inventory_sha256"], "attachment inventory mismatch")
    binding = "inventory-only"
    if "transport" in data:
        require(data["transport"] == output["transport"], "attachment transport mismatch")
        binding = "declared-transport"
    return {**_identity(raw), "format_version": 1, "binding": binding}


def _paths(pairs, rows, label, *, required=False):
    result = {}
    known = {row["id"] for row in rows}
    for name, path in pairs:
        require(name in known and name not in result, f"unknown or duplicate {label} ID")
        result[name] = path
    if required:
        require(result.keys() == known, "supply --artifact ID TAR for every output")
    return result


def _write(path, raw):
    with path.open("xb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


def _check_report(raw, ref):
    require(_identity(raw) == {"sha256": ref["sha256"], "size": ref["size"]}, "native report digest or size mismatch")
    report = read_baseline(io.BytesIO(raw))
    # Only the inventory captured from the published tar is distributable.
    # Rich loader metadata and arbitrary extensions stay in external reports.
    fields(
        report,
        (
            "format_version",
            "query",
            "files",
            "transport",
            "inventory_sha256",
            "coverage",
            "profile",
            "requirements",
            "members",
            "transforms",
            "lto",
            "scripts",
        ),
    )
    require(report["profile"] is None and report["coverage"]["elf"] is None, "unexpected ELF analysis")
    require(
        not any(report[k] for k in ("requirements", "members", "transforms", "lto", "scripts")),
        "unexpected external evidence",
    )
    fields(
        report["coverage"],
        ("elf", "unaudited", "unresolved", "unmatched_members", "ambiguous_outputs", "lto_gaps", "script_gaps"),
    )
    for entry in report["files"]:
        keys = ["type", "path", "mode", "uid", "gid"]
        if entry["type"] in ("file", "hardlink"):
            keys += ["size", "sha256", "elf"]
        if entry["type"] in ("symlink", "hardlink"):
            keys.append("target")
        if entry["type"] in ("char", "block"):
            keys.append("device")
            device = entry.get("device")
            require(isinstance(device, list) and len(device) == 2 and all(type(n) is int for n in device), "device")
        fields(entry, keys)
    require(encode_record(report) == raw, "noncanonical release report")
    return report


def _check_directory(fd, budget, expected, *, on_report, allow_missing):
    with _open("manifest.json", fd) as stream:
        raw = bounded(stream, budget)
    digest = hashlib.sha256(raw).hexdigest()
    with _open("manifest.sha256", fd) as stream:
        require(stream.read(66) == (digest + "\n").encode(), "manifest checksum mismatch")
    require(expected is None or digest == expected, "unexpected manifest digest")
    manifest = decode(raw)
    validate_records(manifest, published=True)
    require(raw == encode_record(manifest), "noncanonical manifest")
    verified = {}
    for output in manifest["outputs"]:
        ref = output["report"]
        name = ref["sha256"] + ".json"
        if name not in verified:
            try:
                stream = _open(name, fd)
            except FileNotFoundError:
                if not allow_missing:
                    raise
                verified[name] = ref["size"], (output["transport"], output["inventory_sha256"])
                continue
            with stream:
                raw = bounded(stream, budget)
            report = _check_report(raw, ref)
            verified[name] = len(raw), (report["transport"], report["inventory_sha256"])
            if on_report is not None:
                on_report(ref["sha256"], report)
            del report
        size, binding = verified[name]
        require(
            size == ref["size"] and binding == (output["transport"], output["inventory_sha256"]),
            "inconsistent output and native report binding",
        )
    names = {"manifest.json", "manifest.sha256", *verified}
    with os.scandir(fd) as entries:
        for entry in entries:
            require(entry.name in names, "unexpected file in release directory")
    return manifest, digest


def read_release(directory, budget, expected, *, on_report=None, allow_missing=False):
    """Stream distinct inventories through the same checks as standalone validation."""
    fd = os.open(directory, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        return _check_directory(fd, budget, expected, on_report=on_report, allow_missing=allow_missing)
    finally:
        os.close(fd)


def validate_release(directory, *, artifacts=(), attachments=(), inputs=(), expected=None):
    budget = Budget()
    manifest, digest = read_release(directory, budget, expected)
    outputs = manifest["outputs"]
    archives = _paths(artifacts, outputs, "artifact")
    reports = _paths(attachments, outputs, "attachment")
    supplied = _paths(inputs, manifest["inputs"], "input")
    for output in outputs:
        name = output["id"]
        if name in archives:
            capture, _ = _capture(archives[name])
            require(all(output[k] == v for k, v in capture.items()), "archive no longer matches release")
        if name in reports:
            require(output.get("attachment") == _attachment(reports[name], output, budget), "stale report attachment")
    for row in manifest["inputs"]:
        if row["id"] in supplied:
            require(_bytes(supplied[row["id"]]) == row["expected"], "input digest or size mismatch")
    return manifest, digest


def export_release(spec, destination, *, artifacts, attachments=(), inputs=()):
    destination = Path(destination)
    if os.path.lexists(destination):
        raise ValueError("Release destination already exists")
    budget = Budget()
    with _open(spec) as stream:
        manifest = decode(bounded(stream, budget))
    validate_records(manifest, published=False)
    manifest.update(query="sbom-release", provenance="manual")
    outputs = manifest["outputs"]
    imports = manifest.setdefault("inputs", [])
    archives = _paths(artifacts, outputs, "artifact", required=True)
    reports = _paths(attachments, outputs, "attachment")
    supplied = _paths(inputs, imports, "input")
    for row in imports:
        row["status"] = "unverified"
        if row["id"] in supplied:
            row["observed"] = _bytes(supplied[row["id"]])
            require(row["observed"] == row["expected"], "input digest or size mismatch")
            row["status"] = "matched"

    # Stage on the destination filesystem. Only a fully readable bundle can
    # become visible at its final name, even on interruption or ENOSPC.
    stage = Path(tempfile.mkdtemp(prefix=".bst-release-", dir=destination.parent))
    try:
        written = set()
        for output in outputs:
            name = output["id"]
            capture, raw = _capture(archives[name])
            output.update(capture)
            if name in reports:
                output["attachment"] = _attachment(reports[name], output, budget)
            digest = capture["report"]["sha256"]
            if digest not in written:
                budget.charge(len(raw))
                _write(stage / (digest + ".json"), raw)
                written.add(digest)
        raw = encode_record(manifest)
        _write(stage / "manifest.json", raw)
        _write(stage / "manifest.sha256", (hashlib.sha256(raw).hexdigest() + "\n").encode())
        result = validate_release(stage)
        if os.path.lexists(destination):
            raise ValueError("Release destination already exists")
        stage.rename(destination)
        return result
    finally:
        if stage.exists():
            shutil.rmtree(stage)

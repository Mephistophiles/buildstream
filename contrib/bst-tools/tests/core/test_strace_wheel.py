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
"""Reject tampering, foreign payloads and stale native tracer caches."""

import runpy
import struct
from pathlib import Path
from zipfile import ZipFile

import pytest

builder = runpy.run_path(str(Path(__file__).resolve().parents[2] / "build_strace.py"))
version = builder["VERSION"]
name = f"bst_tools_strace-{version}-py3-none-linux_x86_64.whl"


def wheel(root, *, machine=62, arch="x86_64", kind=1):
    image = bytearray(120)
    image[:6] = b"\x7fELF\x02\x01"
    struct.pack_into("<H", image, 18, machine)
    struct.pack_into("<Q", image, 32, 64)
    struct.pack_into("<HH", image, 54, 56, 1)
    struct.pack_into("<I", image, 64, kind)
    with ZipFile(root / name, "w") as archive:
        archive.writestr(f"bst_tools_strace-{version}.dist-info/WHEEL", f"Tag: py3-none-linux_{arch}\n")
        archive.writestr("bst_tools_strace/strace", image)
    return root / name


@pytest.fixture(autouse=True)
def linux(monkeypatch):
    monkeypatch.setattr(builder["platform"], "machine", lambda: "x86_64")
    monkeypatch.setattr(builder["sys"], "platform", "linux")
    for key in ("WHEEL", "SOURCE", "SHA256"):
        monkeypatch.delenv("BST_TOOLS_STRACE_" + key, raising=False)


@pytest.mark.parametrize("kwargs", [{"arch": "aarch64"}, {"machine": 183}, {"kind": 3}])
def test_foreign_payload(tmp_path, kwargs):
    path = wheel(tmp_path, **kwargs)
    with pytest.raises(SystemExit):
        builder["validate"](path, builder["digest"](path), "x86_64")


def test_supplied_wheel_requires_external_digest_and_retains_verified_copy(tmp_path, monkeypatch):
    path = wheel(tmp_path)
    cache = tmp_path / "cache"
    monkeypatch.setenv("BST_TOOLS_STRACE_WHEEL", str(path))
    with pytest.raises(SystemExit, match="trusted"):
        builder["main"](cache)
    monkeypatch.setenv("BST_TOOLS_STRACE_SHA256", "0" * 64)
    with pytest.raises(SystemExit, match="SHA-256"):
        builder["main"](cache)
    monkeypatch.setenv("BST_TOOLS_STRACE_SHA256", builder["digest"](path))
    cached = builder["main"](cache)
    path.unlink()
    monkeypatch.delenv("BST_TOOLS_STRACE_WHEEL")
    assert builder["main"](cache, offline=True) == cached
    cached.write_bytes(b"tampered")
    with pytest.raises(SystemExit, match="SHA-256"):
        builder["main"](cache, offline=True)


def test_build_cache_tracks_source_and_recipe(tmp_path, monkeypatch):
    scope = builder["main"].__globals__
    monkeypatch.setitem(scope, "build", lambda work, arch: wheel(work))
    cached = builder["main"](tmp_path)
    assert builder["main"](tmp_path, offline=True) == cached
    monkeypatch.setitem(scope, "SHA256", "new source")
    with pytest.raises(SystemExit, match="Missing cached"):
        builder["main"](tmp_path, offline=True)
    monkeypatch.setitem(scope, "SHA256", builder["SHA256"])
    monkeypatch.setitem(scope, "__file__", str(wheel(tmp_path)))
    with pytest.raises(SystemExit, match="Missing cached"):
        builder["main"](tmp_path, offline=True)

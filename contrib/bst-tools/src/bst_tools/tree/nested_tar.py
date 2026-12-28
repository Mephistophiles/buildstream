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
"""Bounded in-memory tar inspection. Never instantiate an extractor or resolve a link."""

import hashlib
import tarfile
import time
import zlib

from bst_tools.core.archive import archive_name
from bst_tools.core.paths import normalize_path

from .release import _open

CHUNK = 65536
BLOCK = 512
ZERO = bytes(BLOCK)
GZIP = b"\x1f\x8b"
UNSUPPORTED = (b"PK\x03\x04", b"BZh", b"\xfd7zXZ\x00", b"\x28\xb5\x2f\xfd", b"7z\xbc\xaf\x27\x1c")


class Stop(Exception):
    """A branch has insufficient evidence. No partial member list may escape."""


class Limits:
    def __init__(self, *, depth=16, entries=100000, expanded_bytes=128 * 1024 * 1024, paths=100, timeout=30):
        self.depth = depth
        self.entries = entries
        self.expanded_bytes = expanded_bytes
        self.paths = paths
        self.timeout = timeout
        self.deadline = time.monotonic() + timeout
        self.used_entries = self.used_bytes = 0

    def describe(self):
        return {
            "depth": self.depth,
            "entries": self.entries,
            "paths": self.paths,
            "timeout": self.timeout,
            "expanded_bytes": self.expanded_bytes,
        }

    def check(self):
        if time.monotonic() >= self.deadline:
            raise Stop("time-limit")

    def charge(self, size):
        self.check()
        if size > self.expanded_bytes - self.used_bytes:
            raise Stop("expansion-limit")
        self.used_bytes += size

    def entry(self):
        self.check()
        if self.used_entries >= self.entries:
            raise Stop("entry-limit")
        self.used_entries += 1


def candidate(path, data=b""):
    """Suffixes mark unexamined boundaries. Only parsed bytes can establish an inner inventory."""
    name = path.lower()
    if name.endswith((".zip", ".tar.bz2", ".tbz", ".tbz2", ".tar.xz", ".txz", ".tar.zst", ".7z")):
        return "unsupported"
    if name.endswith((".tar", ".tar.gz", ".tgz")):
        return "opaque"
    if data:
        if bytes(data[257:263]) in (b"ustar\0", b"ustar ") or bytes(data[:2]) == GZIP:
            return "opaque"
        if bytes(data[:8]).startswith(UNSUPPORTED):
            return "unsupported"
    return None


def read_root(path, transport, limits):
    limits.charge(transport["size"])
    raw = bytearray()
    sha = hashlib.sha256()
    with _open(path) as stream:
        while chunk := stream.read(min(CHUNK, transport["size"] + 1 - len(raw))):
            limits.check()
            raw.extend(chunk)
            sha.update(chunk)
            if len(raw) > transport["size"]:
                break
    if len(raw) != transport["size"] or sha.hexdigest() != transport["sha256"]:
        raise ValueError("Supplied archive does not match the release transport")
    return memoryview(raw)


def _inflate(data, limits):
    decoder = zlib.decompressobj(31)
    raw = bytearray()
    try:
        for i in range(0, len(data), CHUNK):
            block = data[i : i + CHUNK]
            while block:
                limits.check()
                part = decoder.decompress(block, min(CHUNK, limits.expanded_bytes - limits.used_bytes + 1))
                limits.charge(len(part))
                raw.extend(part)
                block = decoder.unconsumed_tail
                if decoder.eof:
                    if decoder.unused_data or i + CHUNK < len(data):
                        raise Stop("unsupported")
                    return memoryview(raw)
    except zlib.error as exc:
        raise Stop("opaque") from exc
    raise Stop("truncated")


def _digest(data, limits):
    sha = hashlib.sha256()
    for pos in range(0, len(data), CHUNK):
        limits.check()
        sha.update(data[pos : pos + CHUNK])
    return sha.hexdigest()


def inspect(data, limits):
    """Read plain or gzip tar, rejecting extensions that change member layout."""
    if bytes(data[:2]) == GZIP:
        data = _inflate(data, limits)
    if bytes(data[:8]).startswith(UNSUPPORTED):
        raise Stop("unsupported")
    rows, seen = [], {}
    pos = index = 0
    while True:
        limits.check()
        block = bytes(data[pos : pos + BLOCK])
        pos += BLOCK
        if len(block) != BLOCK:
            raise Stop("truncated")
        if block == ZERO:
            if len(data) < pos + BLOCK:
                raise Stop("truncated")
            for offset in range(pos, len(data), CHUNK):
                limits.check()
                if any(data[offset : offset + CHUNK]):
                    raise Stop("unsupported")
            break
        limits.entry()
        try:
            member = tarfile.TarInfo.frombuf(block, "utf-8", "surrogateescape")
            name = archive_name(member.name)
            path = normalize_path(name) if name else "/"
        except (tarfile.HeaderError, ValueError) as exc:
            raise Stop("opaque") from exc
        if member.type not in (tarfile.REGTYPE, tarfile.AREGTYPE, tarfile.DIRTYPE, tarfile.SYMTYPE, tarfile.LNKTYPE):
            raise Stop("unsupported")
        if member.size < 0 or (not member.isreg() and member.size):
            raise Stop("unsupported")
        if path in seen or (path == "/" and not member.isdir()):
            raise Stop("opaque")
        seen[path] = member.isdir()
        end = pos + member.size
        if end > len(data):
            raise Stop("truncated")
        if member.isreg():
            body = data[pos:end]
            rows.append((index, path, (_digest(body, limits), len(body)), body))
        pos += ((member.size + BLOCK - 1) // BLOCK) * BLOCK
        index += 1
    for path in seen:
        limits.check()
        ancestor = path.rpartition("/")[0]
        while ancestor:
            if seen.get(ancestor) is False:
                raise Stop("opaque")
            ancestor = ancestor.rpartition("/")[0]
    return rows

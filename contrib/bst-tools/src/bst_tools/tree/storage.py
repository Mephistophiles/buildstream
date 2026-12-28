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
"""Portable snapshot storage. A packed file uses the ZIP directory as a section index."""

import gzip
import io
import json
import math
import os
import sys
import tempfile
import zipfile
import zlib
from contextlib import contextmanager, nullcontext
from pathlib import Path

FORMATS = ("json", "gzip", "packed")
_SECTIONS = ("graph.json", "details.json", "provenance.jsonl")
_MAGIC = b"PK\x03\x04"


def _number(text):
    value = float(text)
    if not math.isfinite(value):
        raise ValueError(f"Non-finite snapshot number: {text}")
    return value


def _decode(raw):
    # Reject NaN, Infinity and overflowing exponents at decode time. This
    # avoids re-encoding the entire YAML history to check its scalar values.
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    return json.loads(raw, parse_float=_number, parse_constant=_number)


_CHUNK = 1024 * 1024


def _limit(name, default):
    raw = os.environ.get(name, str(default))
    if not raw.isascii() or not raw.isdecimal() or len(raw) > 19 or not 0 < int(raw) < sys.maxsize:
        raise ValueError(f"{name} must be a positive byte count below {sys.maxsize}")
    return int(raw)


def _copy(stream, output, limit, label):
    remaining = limit - output.tell()
    while chunk := stream.read(min(_CHUNK, remaining + 1)):
        if isinstance(chunk, str):
            chunk = chunk.encode("utf-8")
        remaining -= len(chunk)
        if remaining < 0:
            raise ValueError(f"{label} exceeds {limit} bytes")
        output.write(chunk)


def _document(stream, limit, prefix=b""):
    with io.BytesIO() as data:
        if len(prefix) > limit:
            raise ValueError(f"Expanded snapshot exceeds {limit} bytes")
        data.write(prefix)
        _copy(stream, data, limit, "Expanded snapshot")
        return _decode(data.getvalue())


class _Prefixed(io.RawIOBase):
    """Replay the sniffed gzip header on a pipe without buffering the compressed file."""

    def __init__(self, prefix, stream):
        self.prefix = prefix
        self.stream = stream

    def readable(self):
        return True

    def readinto(self, buffer):
        if self.prefix:
            chunk, self.prefix = self.prefix[:len(buffer)], self.prefix[len(buffer):]
        else:
            chunk = self.stream.read(len(buffer))
        buffer[:len(chunk)] = chunk
        return len(chunk)


def _unpack(stream, level, limit):
    with zipfile.ZipFile(stream) as archive:
        members = archive.infolist()
        if any(m.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED) or m.flag_bits & 1 for m in members):
            raise ValueError("Unsupported packed snapshot compression or encryption")
        if "graph.json" not in archive.namelist():
            raise ValueError("Missing packed snapshot graph")
        remaining = limit

        def section(name):
            nonlocal remaining
            # ZipExtFile bounds output by file_size. Charge only requested members.
            remaining -= archive.getinfo(name).file_size
            if remaining < 0:
                raise ValueError(f"Expanded snapshot exceeds {limit} bytes at {name}")
            return archive.open(name)

        with section("graph.json") as entry:
            data = _document(entry, limit)
        if (
            not isinstance(data, dict)
            or type(data.get("storage_version")) is not int
            or data.pop("storage_version") != 1
        ):
            raise ValueError("Unsupported packed snapshot storage version")
        version = data.get("format_version")
        if type(version) is not int or version not in (1, 2, 3):
            raise ValueError("Unsupported packed snapshot format")
        if sorted(archive.namelist()) != sorted(_SECTIONS[:version]) or "details" in data or "provenance" in data:
            raise ValueError("Invalid packed snapshot sections")
        if version >= 2 and level != "graph":
            with section("details.json") as entry:
                data["details"] = _document(entry, limit)
        if version == 3 and level == "full":
            records = {}
            record_limit = _limit("BST_SNAPSHOT_RECORD_BYTES", 64 * _CHUNK)
            with section("provenance.jsonl") as entries:
                while line := entries.readline(record_limit + 1):
                    if len(line) > record_limit:
                        raise ValueError(f"Packed provenance record exceeds {record_limit} bytes")
                    block = _decode(line)
                    if not isinstance(block, dict) or not block or not records.keys().isdisjoint(block):
                        raise ValueError("Invalid or duplicate packed provenance block")
                    records.update(block)
            data["provenance"] = records
        data["format_version"] = min(version, {"graph": 1, "details": 2, "full": 3}[level])
        return data


def load_data(path, level):
    if level not in ("graph", "details", "full"):
        raise ValueError("Unknown snapshot section selection")
    limit = _limit("BST_SNAPSHOT_MAX_BYTES", 512 * _CHUNK)
    source = nullcontext(getattr(sys.stdin, "buffer", sys.stdin)) if path == "-" else open(path, "rb")
    try:
        with source as stream:
            if isinstance(stream, io.TextIOBase):
                return _document(stream, limit)
            prefix = b""
            while len(prefix) < 4:
                chunk = stream.read(4 - len(prefix))
                if not chunk:
                    break
                prefix += chunk
            if prefix == _MAGIC:
                if stream.seekable():
                    stream.seek(0)
                    return _unpack(stream, level, limit)
                spool = _limit("BST_SNAPSHOT_SPOOL_BYTES", 512 * _CHUNK)
                # ZIP needs random access. Count the prefix against the disk budget too.
                if len(prefix) > spool:
                    raise ValueError(f"Packed snapshot spool exceeds {spool} bytes")
                with tempfile.TemporaryFile() as tmp:
                    tmp.write(prefix)
                    _copy(stream, tmp, spool, "Packed snapshot spool")
                    tmp.seek(0)
                    return _unpack(tmp, level, limit)
            if prefix.startswith(b"\x1f\x8b"):
                with io.BufferedReader(_Prefixed(prefix, stream)) as raw:
                    with gzip.GzipFile(fileobj=raw, mode="rb") as decoded:
                        return _document(decoded, limit)
            return _document(stream, limit, prefix)
    except (zipfile.BadZipFile, EOFError, zlib.error, NotImplementedError) as exc:
        raise ValueError(f"Invalid compressed snapshot: {exc}") from exc


@contextmanager
def atomic_file(path, *, binary=True):
    destination = Path(path)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w+b" if binary else "w", encoding=None if binary else "utf-8", dir=destination.parent, delete=False
        ) as stream:
            temporary = stream.name
            yield stream
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, destination)
    finally:
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)


def _compact(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()


def _member(archive, name):
    info = zipfile.ZipInfo(name)  # fixed timestamp for repeatable output
    info.compress_type = zipfile.ZIP_DEFLATED
    return archive.open(info, "w", force_zip64=True)


def _pack(data, stream):
    base = {k: v for k, v in data.items() if k not in ("details", "provenance")}
    base["storage_version"] = 1
    with zipfile.ZipFile(stream, "w") as archive:
        with _member(archive, "graph.json") as entry:
            entry.write(_compact(base))
        if "details" in data:
            with _member(archive, "details.json") as entry:
                entry.write(_compact(data["details"]))
        if "provenance" in data:
            # Keep JSON's shared key strings within a block, while bounding
            # transient encoded history to a small group of elements.
            records = data["provenance"]
            names = sorted(records)
            with _member(archive, "provenance.jsonl") as entry:
                for i in range(0, len(names), 64):
                    entry.write(_compact({n: records[n] for n in names[i : i + 64]}) + b"\n")


def _json_text(data, stream, *, compact=False):
    if compact:
        json.dump(data, stream, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))
    else:
        json.dump(data, stream, ensure_ascii=False, sort_keys=True, allow_nan=False, indent=2)
    stream.write("\n")


def _json_bytes(data, stream, *, compact=False):
    text = io.TextIOWrapper(stream, encoding="utf-8", newline="\n")
    try:
        _json_text(data, text, compact=compact)
    finally:
        text.detach()


def write_data(data, path, storage=None):
    if storage is None:
        storage = {".gz": "gzip", ".bstsnap": "packed"}.get(Path(path).suffix.lower(), "json")
    if storage not in FORMATS:
        raise ValueError(f"Unknown snapshot format: {storage}")
    if path == "-" and storage == "json":
        _json_text(data, sys.stdout)
        return
    if path == "-" and (sys.stdout.isatty() or not hasattr(sys.stdout, "buffer")):
        raise ValueError("Redirect compressed snapshot output to a file or pipe")
    with nullcontext(sys.stdout.buffer) if path == "-" else atomic_file(path) as stream:
        if storage == "packed":
            _pack(data, stream)
        elif storage == "gzip":
            with gzip.GzipFile(filename="", mode="wb", fileobj=stream, compresslevel=3, mtime=0) as encoded:
                _json_bytes(data, encoded, compact=True)
        else:
            _json_bytes(data, stream)

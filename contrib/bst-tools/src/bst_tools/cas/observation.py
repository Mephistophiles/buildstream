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
"""Private, streaming observations for offline CAS turnover."""

import hashlib
import json
import os
import sqlite3
from contextlib import closing
from tempfile import NamedTemporaryFile

from bst_tools.core.json_input import Budget, records

from . import bindings
from .digest import digest_parts

HEADER = {"query": "cas-observation", "format_version": 1}
IDENTITY = ("worker", "cas_directory", "refs_directory", "scope")
MAX_BYTES = 1024**3
CHUNK = 128

STAGING_SCHEMA = """
PRAGMA cache_size=-8192;
PRAGMA temp_store=FILE;
PRAGMA foreign_keys=ON;
CREATE TABLE trees(root TEXT PRIMARY KEY, id INTEGER UNIQUE) WITHOUT ROWID;
CREATE TABLE files(tree INTEGER, hash BLOB, size INTEGER, PRIMARY KEY(tree,hash)) WITHOUT ROWID;
CREATE TABLE refs(element TEXT, alias TEXT, key TEXT, files TEXT REFERENCES trees(root),
                  buildtree TEXT REFERENCES trees(root), PRIMARY KEY(element,alias)) WITHOUT ROWID;
CREATE TABLE sizes(hash BLOB PRIMARY KEY, size INTEGER) WITHOUT ROWID;
"""


def validate_capture(worker, sequence):
    if not isinstance(worker, str) or not worker.isprintable() or not worker.strip() or len(worker) > 128:
        raise ValueError("Supply --worker with a stable worker name of up to 128 printable characters")
    if not bindings._count(sequence) or not sequence:
        raise ValueError("Supply --sequence with a positive capture number")


def _line(record):
    return (json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n").encode()


def save(path, header, content, packages, unique_bytes):
    """Reuse the scan's private tree table. Never reopen the live cache for export."""
    budget = Budget(MAX_BYTES)
    checksum = hashlib.sha256()
    check = content.index.check
    with NamedTemporaryFile(dir=path.parent, prefix=".bst-observation-") as stream:

        def emit(record):
            check()
            line = _line(record)
            if len(line) > bindings.MAX_LINE:
                raise ValueError("Observation record byte limit exceeded")
            budget.charge(len(line))
            checksum.update(line)
            stream.write(line)

        emit({**HEADER, **header})
        roots = list(content.trees)
        members = refs = 0
        for number, digest in enumerate(roots):
            emit({"type": "tree", "root": digest})
            cursor = content.db.execute("SELECT digest,size FROM files WHERE tree=? ORDER BY digest", (number,))
            while chunk := cursor.fetchmany(CHUNK):
                emit({"type": "files", "members": [f"{h.hex()}/{size}" for h, size in chunk]})
                members += len(chunk)
        for name, entries in sorted(packages.items()):
            for ref, (key, (files, build)) in sorted(entries.items()):
                refs += 1
                emit(
                    {
                        "type": "ref",
                        "element": name,
                        "alias": ref.rsplit("/", 1)[1],
                        "strong_key": key or None,
                        "files": roots[files] if files is not None else None,
                        "buildtree": roots[build] if build is not None else None,
                    }
                )
        observation_id = checksum.hexdigest()
        emit(
            {
                "type": "end",
                "complete": True,
                "id": observation_id,
                "refs": refs,
                "trees": len(roots),
                "members": members,
                "unique_bytes": unique_bytes,
            }
        )
        stream.flush()
        check()
        os.link(stream.name, path)
    return observation_id


def _header(row):
    fields = {*HEADER, *IDENTITY, "sequence", "started_ns", "finished_ns"}
    if set(row) != fields or type(row["format_version"]) is not int or any(row[k] != v for k, v in HEADER.items()):
        raise ValueError("Expected bst-cas explore --observation v1")
    validate_capture(row["worker"], row["sequence"])
    if (
        row["scope"] not in ("all", "files", "buildtree")
        or any(
            not isinstance(row[k], str) or not row[k].startswith("/") or "\0" in row[k]
            for k in ("cas_directory", "refs_directory")
        )
        or not bindings._count(row["started_ns"])
        or not bindings._count(row["finished_ns"])
        or row["finished_ns"] < row["started_ns"]
    ):
        raise ValueError("Invalid observation identity or capture interval")
    return row


def load(db, stream, budget, check=None):
    """Stream one observation into disposable staging tables, checking the terminal seal."""
    checksum = hashlib.sha256()
    start = budget.remaining
    header = end = None
    trees = members = refs = 0
    for number, row in records(stream, budget=budget, limit=bindings.MAX_LINE, label="CAS observation"):
        if check is not None:
            check()
        if start - budget.remaining > MAX_BYTES:
            raise ValueError("Observation byte limit exceeded")
        if not isinstance(row, dict) or end is not None:
            raise ValueError("Invalid or trailing observation record")
        kind = row.get("type")
        if number == 1:
            header = _header(row)
        elif kind == "tree" and not refs and set(row) == {"type", "root"}:
            digest_parts(row["root"])
            trees += 1
            db.execute("INSERT INTO trees VALUES (?,?)", (row["root"], trees))
        elif kind == "files" and trees and not refs and set(row) == {"type", "members"}:
            chunk = row["members"]
            if not isinstance(chunk, list) or not 1 <= len(chunk) <= CHUNK:
                raise ValueError("Invalid observation file chunk")
            db.executemany(
                "INSERT INTO files VALUES (?,?,?)",
                ((trees, bytes.fromhex(h), size) for h, size in map(digest_parts, chunk)),
            )
            members += len(chunk)
        elif kind == "ref":
            name = row.get("element")
            if (
                not isinstance(name, str)
                or name.count("/") != 1
                or not all(bindings._name(part) for part in name.split("/"))
                or not bindings._name(row.get("alias"))
            ):
                raise ValueError("Invalid observation ref")
            key, files, build = bindings._binding({k: v for k, v in row.items() if k != "element"}, header["scope"])
            if not files and not build:
                raise ValueError("Expected a selected tree for each observation ref")
            db.execute("INSERT INTO refs VALUES (?,?,?,?,?)", (name, row["alias"], key, files, build))
            refs += 1
        elif kind == "end":
            end = row
            continue
        else:
            raise ValueError(f"Unknown or misplaced observation record at line {number}")
        checksum.update(_line(row))
    counts = {"refs": refs, "trees": trees, "members": members}
    if (
        not end
        or set(end) != {"type", "complete", "id", "unique_bytes", *counts}
        or end["complete"] is not True
        or end["id"] != checksum.hexdigest()
        or not bindings._count(end["unique_bytes"])
        or any(not bindings._count(end[k]) or end[k] != v for k, v in counts.items())
    ):
        raise ValueError("Incomplete observation or mismatched ID or counts")
    db.execute("""CREATE TABLE roots AS
        SELECT element,files AS root FROM refs WHERE files IS NOT NULL
        UNION SELECT element,buildtree FROM refs WHERE buildtree IS NOT NULL""")
    if db.execute("SELECT 1 FROM trees WHERE root NOT IN (SELECT root FROM roots) LIMIT 1").fetchone():
        raise ValueError("Unreferenced observation tree")
    db.execute("INSERT OR IGNORE INTO sizes SELECT hash,size FROM files")
    if db.execute("SELECT 1 FROM files f JOIN sizes s USING(hash) WHERE f.size<>s.size LIMIT 1").fetchone():
        raise ValueError("Conflicting sizes for the same file hash")
    return {**header, "id": end["id"], "unique_bytes": end["unique_bytes"]}


def variant_roots(stream, package, key, check):
    """Select installed roots and optional capture identity from either private v1 format."""
    if bindings.is_inventory(stream):
        return bindings.variant_roots(stream, package, key, check), None
    bindings.validate_package(package)
    try:
        with closing(sqlite3.connect("")) as db:
            db.executescript(STAGING_SCHEMA)
            db.set_progress_handler(check, 10000)
            header = load(db, stream, Budget(MAX_BYTES), check)
            if db.execute("SELECT coalesce(sum(size),0) FROM sizes").fetchone()[0] != header["unique_bytes"]:
                raise ValueError("Inconsistent observation byte total")
            roots = set()
            for (root,) in db.execute("SELECT DISTINCT files FROM refs WHERE element=? AND key=?", (package, key)):
                check()
                if len(roots) >= bindings.MAX_REFS:
                    raise ValueError("Too many observed roots for one key")
                roots.add(digest_parts(root) if root else None)
            check()
            return frozenset(roots), {k: header[k] for k in ("id", "sequence", "scope")}
    except sqlite3.Error as exc:
        # SQLite converts a deadline exception in its progress handler to SQLITE_INTERRUPT.
        check()
        raise ValueError(f"Invalid CAS observation or temporary database error: {exc}") from exc

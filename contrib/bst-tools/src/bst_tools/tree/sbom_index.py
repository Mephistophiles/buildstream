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
"""Disposable local postings for saved SBOM reports. Source bytes always select the cache key."""

import hashlib
import io
import os
import sqlite3
import stat
from contextlib import contextmanager
from pathlib import Path

from bst_tools.core.json_input import bounded, decode
from bst_tools.core.paths import normalize_path

from .nested_tar import candidate
from .release import _decode_report, encode_record
from .sbom_diff import read_baseline

APPLICATION = 0x42535449  # BSTI
SCHEMA = 1
# Increment when validation, path interpretation or saved evidence semantics change.
READER = 1

_TABLES = (
    """CREATE TABLE reports (
        id INTEGER PRIMARY KEY, kind TEXT NOT NULL, digest TEXT NOT NULL, reader INTEGER NOT NULL,
        metadata BLOB NOT NULL, UNIQUE(kind,digest,reader))""",
    """CREATE TABLE postings (
        report INTEGER REFERENCES reports ON DELETE CASCADE, ordinal INTEGER, path BLOB NOT NULL,
        sha TEXT, size TEXT, boundary INTEGER, PRIMARY KEY(report,ordinal)) WITHOUT ROWID""",
    "CREATE INDEX by_digest ON postings(sha,report)",
    "CREATE INDEX by_path ON postings(report,path)",
    "CREATE INDEX boundaries ON postings(report,ordinal) WHERE boundary=1",
    """CREATE TABLE occurrences (
        kind TEXT, name BLOB, report INTEGER REFERENCES reports, PRIMARY KEY(kind,name)) WITHOUT ROWID""",
)


def _connect(path):
    # Open as an ordinary file, never interpret the CLI value as an SQLite URI.
    path = Path(path).absolute()
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("Expected a private regular index file")
        return sqlite3.connect(path, isolation_level=None)
    finally:
        os.close(fd)


def _begin(db):
    db.execute("PRAGMA trusted_schema=OFF")
    db.execute("PRAGMA foreign_keys=ON")
    existing = db.execute("PRAGMA page_count").fetchone()[0]
    db.execute("BEGIN IMMEDIATE")
    app = db.execute("PRAGMA application_id").fetchone()[0]
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if app == APPLICATION and version == SCHEMA:
        return
    if app or version or existing:
        raise ValueError("Not a compatible bst-sbom index. Choose a new local file")
    for sql in _TABLES:
        db.execute(sql)
    db.execute(f"PRAGMA application_id={APPLICATION}")
    db.execute(f"PRAGMA user_version={SCHEMA}")


@contextmanager
def open_index(path, kind, *, roots=()):
    """Publish one complete selection or roll back, including on Ctrl-C."""
    if path is None:
        yield None
        return
    target = Path(path).resolve()
    if any(target.is_relative_to(Path(root).resolve()) for root in roots):
        raise ValueError("Keep the local index outside release directories")
    try:
        db = _connect(path)
        try:
            _begin(db)
            index = Index(db, kind)
            yield index
            index.finish()
            db.commit()
        finally:
            # close() rolls back an outstanding explicit transaction.
            db.close()
    except sqlite3.Error as exc:
        raise ValueError(f"Cannot use bst-sbom index: {exc}") from exc


def _key(text):
    return text.encode("utf-8", "surrogatepass")


def _postings(number, files, native):
    for ordinal, row in enumerate(files):
        if native or row["type"] == "file":
            yield (
                number,
                ordinal,
                _key(row["path"]),
                row.get("sha256"),
                str(row.get("size", 0)),
                int(not native and bool(candidate(row["path"]))),
            )


class Index:
    def __init__(self, db, kind):
        self.db = db
        self.kind = kind
        self.ids = {}
        self.current = {}
        self.stats = {"imported": 0, "reused": 0, "removed": 0, "postings": 0}

    def _load(self, digest, raw):
        db = self.db
        key = self.kind, digest, READER
        found = db.execute("SELECT id,metadata FROM reports WHERE kind=? AND digest=? AND reader=?", key).fetchone()
        if found:
            number, saved = found
            meta = decode(saved)
            self.stats["reused"] += 1
        else:
            native = self.kind == "native"
            report = read_baseline(io.BytesIO(raw)) if native else _decode_report(raw)
            if native:
                meta = {
                    k: report[k]
                    for k in ("coverage", "profile", "inventory_sha256", "members", "requirements", "transforms")
                }
            else:
                meta = {k: report[k] for k in ("transport", "inventory_sha256")}
                meta["entries"] = len(report["files"])
            number = db.execute(
                "INSERT INTO reports(kind,digest,reader,metadata) VALUES(?,?,?,?)", (*key, encode_record(meta))
            ).lastrowid
            db.executemany("INSERT INTO postings VALUES(?,?,?,?,?,?)", _postings(number, report["files"], native))
            self.stats["imported"] += 1
        self.ids[digest] = number
        return number, meta

    def release_report(self, digest, raw):
        if self.kind != "release":
            raise ValueError("Expected a release index")
        return self._load(digest, raw)[1]

    def native(self, name, path, budget, provider, filename):
        if self.kind != "native":
            raise ValueError("Expected a native inventory index")
        with open(path, "rb") as stream:
            raw = bounded(stream, budget)
        number, report = self._load(hashlib.sha256(raw).hexdigest(), raw)
        self.current[_key(name)] = number
        # For simple inventories a digest or path is sufficient. Rich evidence
        # needs the original per-image contexts and selection order.
        where, args = "report=?", (number,)
        if not (report["members"] or report["transforms"] or report["requirements"]):
            if provider is not None:
                where, args = "sha=? AND report=?", (provider, number)
            elif filename is not None:
                where, args = "report=? AND path=?", (number, _key(normalize_path(filename)))
            else:
                where, args = "0", ()
        rows = self.db.execute("SELECT path,sha FROM postings WHERE " + where + " ORDER BY ordinal", args)
        files = []
        for pathname, sha in rows:
            item = {"path": pathname.decode("utf-8", "surrogatepass")}
            if sha is not None:
                item["sha256"] = sha
            files.append(item)
        self.stats["postings"] += len(files)
        return {**report, "files": files}

    def project(self, graph, *, destination=None, full=False):
        """Load only plausible archive edges, preserving report and member order."""
        db = self.db
        parents = {}
        for key, (digest, cutoff) in graph.members.items():
            number = self.ids[digest]
            rows = []
            parents[number] = (cutoff, rows)
            graph.members[key] = (digest, rows)
        for name, key in graph.outputs.items():
            if key in graph.members:
                # A comparison may bind the same scoped name to different
                # inventories. Retain both until the transaction commits.
                digest = graph.members[key][0]
                self.current[_key(name + "\0" + digest)] = self.ids[digest]
        db.execute("CREATE TEMP TABLE active(report INTEGER PRIMARY KEY, cutoff INTEGER)")
        db.executemany("INSERT INTO active VALUES(?,?)", ((n, v[0]) for n, v in parents.items()))
        if full:
            sql = """SELECT p.report,p.ordinal FROM active a CROSS JOIN postings p
                     WHERE p.report=a.report AND p.ordinal<a.cutoff"""
            args = ()
        else:
            db.execute("CREATE TEMP TABLE wanted(sha TEXT PRIMARY KEY) WITHOUT ROWID")
            db.executemany("INSERT OR IGNORE INTO wanted VALUES(?)", ((k[0],) for k in graph.nodes))
            # Include opaque boundaries even without a child, and loose files
            # at the requested destination, to preserve negative evidence.
            sql = """SELECT p.report,p.ordinal FROM wanted w CROSS JOIN postings p INDEXED BY by_digest
                     JOIN active a ON a.report=p.report WHERE p.sha=w.sha AND p.ordinal<a.cutoff
                     UNION SELECT p.report,p.ordinal FROM active a CROSS JOIN postings p INDEXED BY boundaries
                     WHERE p.boundary=1 AND p.report=a.report AND p.ordinal<a.cutoff"""
            args = ()
            if destination is not None:
                sql += """ UNION SELECT p.report,p.ordinal FROM active a CROSS JOIN postings p INDEXED BY by_path
                           WHERE p.report=a.report AND p.path=? AND p.ordinal<a.cutoff"""
                args = (_key(destination),)
        query = f"""SELECT p.report,p.ordinal,p.path,p.sha,p.size FROM ({sql}) hits
                    CROSS JOIN postings p ON p.report=hits.report AND p.ordinal=hits.ordinal
                    ORDER BY p.report,p.ordinal"""
        for number, ordinal, path, sha, size in db.execute(query, args):
            parents[number][1].append((ordinal, path.decode("utf-8", "surrogatepass"), (sha, int(size))))
            self.stats["postings"] += 1
        db.execute("DROP TABLE temp.active")
        if not full:
            db.execute("DROP TABLE temp.wanted")

    def finish(self):
        # Never use yesterday's occurrence bindings as input to today's search.
        db = self.db
        previous = dict(db.execute("SELECT name,report FROM occurrences WHERE kind=?", (self.kind,)))
        db.executemany(
            "DELETE FROM occurrences WHERE kind=? AND name=?",
            ((self.kind, name) for name in previous.keys() - self.current.keys()),
        )
        db.executemany(
            "INSERT OR REPLACE INTO occurrences VALUES(?,?,?)",
            ((self.kind, name, ref) for name, ref in self.current.items() if previous.get(name) != ref),
        )
        self.stats["removed"] = db.execute(
            "DELETE FROM reports WHERE kind=? AND id NOT IN (SELECT report FROM occurrences WHERE kind=?)",
            (self.kind, self.kind),
        ).rowcount

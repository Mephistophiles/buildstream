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
"""Ownership checks for private, rebuildable SQLite indexes."""

import os
import re
import sqlite3
import stat
from pathlib import Path


def _canonical(sql):
    # Compare complete DDL, including keys, constraints, indexes and triggers.
    # SQLite drops IF NOT EXISTS from stored CREATE statements.
    return re.sub(r"\s*([(),])\s*", r"\1", " ".join(sql.lower().split()))


def _layout(db, statements):
    expected = {_canonical(sql) for sql in statements}
    # Implicit indexes have no SQL and are defined by the table constraints.
    for (sql,) in db.execute("SELECT sql FROM sqlite_master WHERE sql IS NOT NULL"):
        value = _canonical(sql)
        if value not in expected:
            return False
        expected.remove(value)
    return not expected


def _identity(db):
    return db.execute("PRAGMA application_id").fetchone()[0], db.execute("PRAGMA user_version").fetchone()[0]


def check_index(db, application, version, statements):
    """Check inside a write transaction before deleting rows on a long-lived connection."""
    return _identity(db) == (application, version) and _layout(db, statements)


def _begin(db, application, version, statements, legacy):
    db.execute("PRAGMA trusted_schema=OFF")
    db.execute("PRAGMA foreign_keys=ON")
    # BEGIN IMMEDIATE can allocate the first page even in an empty file.
    fresh = db.execute("PRAGMA page_count").fetchone()[0] == 0
    db.execute("BEGIN IMMEDIATE")
    identity, schema = _identity(db)
    if (identity, schema) == (application, version):
        return _layout(db, statements)
    if fresh and not identity and not schema and not db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
        for sql in statements:
            db.execute(sql)
    elif not (legacy is not None and (identity, schema) == (0, legacy) and _layout(db, statements)):
        return False
    # The only supported legacy layout has identical DDL. Keep its rows.
    db.execute(f"PRAGMA application_id={application}")
    db.execute(f"PRAGMA user_version={version}")
    return True


def begin_index(path, application, version, statements, *, tool, option, legacy=None, **options):
    """Return a checked connection inside a transaction. The caller owns commit and close."""
    path = Path(path).absolute()
    guidance = f"Keep the original file and choose a new {option} path."
    flags = os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        fd = os.open(path, flags, 0o600)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError(f"Expected a private regular {tool} index file. {guidance}")
            db = sqlite3.connect(path, isolation_level=None, **options)
        finally:
            os.close(fd)
        try:
            if not _begin(db, application, version, statements, legacy):
                raise ValueError(f"Incompatible {tool} index database or mixed schema. {guidance}")
            return db
        except BaseException:
            db.close()  # Rolls back partial DDL and identity changes.
            raise
    except (OSError, sqlite3.Error) as error:
        raise ValueError(f"Cannot open {tool} index database: {error}. {guidance}") from error

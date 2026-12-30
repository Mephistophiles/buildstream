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
"""Cross-tool safety at the shared SQLite open boundary."""

import json
import sqlite3
from contextlib import closing

import pytest

from bst_tools.cas.cli import main
from bst_tools.cas.index import APPLICATION, SCHEMA, Index
from bst_tools.tree import sbom_index

# Snapshot of the untagged writer, deliberately independent of current DDL.
LEGACY = """
CREATE TABLE IF NOT EXISTS trees (
    digest TEXT PRIMARY KEY, payload TEXT NOT NULL, checksum TEXT NOT NULL, accessed REAL NOT NULL);
CREATE TABLE IF NOT EXISTS analyses (
    digest TEXT NOT NULL, namespace TEXT NOT NULL, payload TEXT NOT NULL,
    checksum TEXT NOT NULL, accessed REAL NOT NULL, PRIMARY KEY (digest, namespace));
CREATE TABLE IF NOT EXISTS verified (
    location TEXT NOT NULL, digest TEXT NOT NULL, signature TEXT NOT NULL, PRIMARY KEY (location, digest));
PRAGMA user_version=1;
"""


def snapshot(path):
    with closing(sqlite3.connect(path)) as db:
        return (
            db.execute("PRAGMA application_id").fetchone()[0],
            db.execute("PRAGMA user_version").fetchone()[0],
            db.execute("PRAGMA journal_mode").fetchone()[0],
            list(db.iterdump()),
            path.read_bytes(),
        )


@pytest.mark.parametrize(
    "kind", ["sbom", "mixed", "foreign", "partial", "wrong-layout", "future", "trigger", "empty-db"]
)
def test_foreign_indexes_stay_untouched(cas, tmp_path, capsys, kind):
    path = tmp_path / "existing.sqlite"
    if kind in ("sbom", "mixed"):
        with sbom_index.open_index(path, "native"):
            pass
    with closing(sqlite3.connect(path, isolation_level=None)) as db:
        if kind in ("mixed", "trigger", "future"):
            db.executescript(LEGACY)
        if kind == "foreign":
            db.executescript("CREATE TABLE notes(body TEXT); INSERT INTO notes VALUES('important');")
        if kind == "partial":
            db.executescript("CREATE TABLE trees (digest TEXT PRIMARY KEY); PRAGMA user_version=1;")
        if kind == "wrong-layout":
            db.executescript(LEGACY.replace("accessed REAL NOT NULL", "accessed REAL"))
        if kind == "future":
            db.execute(f"PRAGMA application_id={APPLICATION}")
            db.execute("PRAGMA user_version=99")
        if kind == "trigger":
            db.execute("CREATE TRIGGER extra AFTER DELETE ON verified BEGIN DELETE FROM trees; END")
        if kind == "empty-db":
            db.execute("VACUUM")
    before = snapshot(path)
    for command in (["stats"], ["find", "*"], ["prune", "--older-than", "0"]):
        assert main([*command, "--cas-index", str(path), "--cas-directory", str(cas.directory), "--json"]) == 2
        assert "--cas-index" in json.loads(capsys.readouterr().out)["error"]
        assert snapshot(path) == before
    if kind == "mixed":
        with pytest.raises(ValueError, match="--index"):
            with sbom_index.open_index(path, "native"):
                pytest.fail("accepted mixed index")
        assert snapshot(path) == before


def test_fresh_private_file_and_cas_root_first(cas, tmp_path, database):
    with pytest.raises(OSError):
        Index(tmp_path / "absent", database)
    assert not database.parent.exists()
    database.parent.mkdir()
    database.touch(mode=0o600)
    with Index(cas.directory, database, serialized_workers=True):
        pass
    before = snapshot(database)
    assert before[:3] == (APPLICATION, SCHEMA, "wal")
    assert APPLICATION != sbom_index.APPLICATION
    with pytest.raises(ValueError, match="--index"):
        with sbom_index.open_index(database, "native"):
            pytest.fail("accepted CAS index")
    assert snapshot(database) == before
    link = tmp_path / "alias"
    link.symlink_to(database)
    with pytest.raises(ValueError, match="--cas-index"):
        Index(cas.directory, link)
    link.unlink()
    link.hardlink_to(database)
    with pytest.raises(ValueError, match="--cas-index"):
        Index(cas.directory, database)
    assert snapshot(database) == before


def test_legacy_upgrade_is_atomic_and_warm(cas, database, monkeypatch):
    file = cas.put(b"data")
    root = cas.tree(files=[("x", file, False)])
    with Index(cas.directory, database) as index:
        index.tree(root)
        index.analyze(file, "test", lambda f: f.read().decode())
    with closing(sqlite3.connect(database, isolation_level=None)) as db:
        db.execute("PRAGMA journal_mode=delete")
        db.execute("PRAGMA application_id=0")
        db.execute("PRAGMA user_version=1")
    before = snapshot(database)
    connect = sqlite3.connect

    def interrupt(*args, **kwargs):
        db = connect(*args, **kwargs)
        db.set_authorizer(
            lambda op, key, value, *_: (
                sqlite3.SQLITE_DENY
                if op == sqlite3.SQLITE_PRAGMA and key == "user_version" and value
                else sqlite3.SQLITE_OK
            )
        )
        return db

    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", interrupt)
        with pytest.raises(ValueError, match="--cas-index"):
            Index(cas.directory, database)
    assert before == snapshot(database)
    with Index(cas.directory, database) as index:
        assert index.tree(root)[0]["path"] == "/x" and index.hits == 1
        assert index.analyze(file, "test", lambda f: pytest.fail("lost analysis")) == "data"
        cas.path(file).unlink()
        assert index.find("/x")
        with pytest.raises(ValueError, match="unavailable"):
            index.tree(root)
        assert index.prune(0) == {"trees": 1, "analyses": 1}
    assert snapshot(database)[:3] == (APPLICATION, SCHEMA, "wal")


def test_prune_rechecks_open_index(cas, database):
    with Index(cas.directory, database) as index:
        index.tree(cas.tree())
        with closing(sqlite3.connect(database, isolation_level=None)) as other:
            other.execute("CREATE TABLE unrelated(note TEXT)")
        with pytest.raises(ValueError, match="--cas-index"):
            index.prune(0)
        assert index.stats()["trees"] == 1

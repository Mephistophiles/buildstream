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
"""SQLite inventories keyed by immutable REAPI tree digests, never by owner names."""

import fnmatch
import functools
import hashlib
import json
import os
import sqlite3
import stat
import time
from contextlib import contextmanager
from pathlib import Path

from google.protobuf.message import DecodeError

from bst_tools.core.cancellation import Cancelled
from bst_tools.core.sqlite_index import begin_index, check_index

from .digest import digest_parts
from .reapi import Directory

APPLICATION = 0x42535443  # BSTC
SCHEMA = 2
_TABLES = (
    """CREATE TABLE trees (
        digest TEXT PRIMARY KEY, payload TEXT NOT NULL, checksum TEXT NOT NULL,
        accessed REAL NOT NULL)""",
    """CREATE TABLE analyses (
        digest TEXT NOT NULL, namespace TEXT NOT NULL,
        payload TEXT NOT NULL, checksum TEXT NOT NULL, accessed REAL NOT NULL,
        PRIMARY KEY (digest, namespace))""",
    """CREATE TABLE verified (
        location TEXT NOT NULL, digest TEXT NOT NULL, signature TEXT NOT NULL,
        PRIMARY KEY (location, digest))""",
)

MAX_DIRECTORY = 16 * 1024 * 1024
MAX_ENTRIES = 1_000_000
MAX_DEPTH = 256


def encode(value):
    payload = json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    return payload, hashlib.sha256(payload.encode()).hexdigest()


def decode(payload, checksum):
    if hashlib.sha256(payload.encode()).hexdigest() != checksum:
        raise ValueError("CAS index record is corrupt; clear the derived index and retry")
    return json.loads(payload)


def database_errors(method):
    @functools.wraps(method)
    def wrapped(*args, **kwargs):
        try:
            return method(*args, **kwargs)
        except sqlite3.Error as error:
            raise ValueError("CAS index database: " + str(error)) from error

    return wrapped


class Index:
    """Read the local BuildStream objects/HH/HASH layout; store only derived data.

    The directory is explicit: do not guess a project's configured cachedir.
    Remote storage-service caches must first be made available locally.
    """

    @database_errors
    def __init__(self, cas_directory, database=None, *, cancelled=None, serialized_workers=False):
        self.cancelled = cancelled
        if not cas_directory:
            raise ValueError("Set --cas-directory or BST_CAS_DIRECTORY to the local BuildStream cas directory")
        self.cas_directory = Path(cas_directory).expanduser().resolve()
        cache_home = Path(os.environ.get("XDG_CACHE_HOME", str(Path.home() / ".cache")))
        self.database = (
            Path(database or os.environ.get("BST_CAS_INDEX") or cache_home / "bst-cas" / "index.sqlite3")
            .expanduser()
            .absolute()
        )
        if self.database.resolve().is_relative_to(self.cas_directory):
            raise ValueError("The derived index must be outside the read-only CAS directory")
        self.objects_fd = os.open(self.cas_directory / "objects", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        self.db = None
        try:
            self.database.parent.mkdir(parents=True, exist_ok=True)
            # The TUI serializes consecutive operations on different workers.
            self.db = begin_index(
                self.database,
                APPLICATION,
                SCHEMA,
                _TABLES,
                tool="bst-cas",
                option="--cas-index",
                legacy=1,
                timeout=30,
                check_same_thread=not serialized_workers,
            )
            self.db.commit()
            # SQLite requires a separate transaction for journal mode changes.
            self.db.execute("PRAGMA journal_mode=WAL")
        except BaseException:
            self.close()
            raise
        self.hits = self.misses = self.analysis_hits = self.analysis_misses = 0
        self.identity_queries = self.shared_tree_reuses = 0
        self.directory_verifications = self.file_probes = self.file_reads = 0
        self._presence = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        if self.objects_fd is not None:
            os.close(self.objects_fd)
            self.objects_fd = None
        if self.db is not None:
            self.db.close()

    def check(self):
        if self.objects_fd is None:
            raise ValueError("CAS index is closed")
        if self.cancelled is not None and self.cancelled.is_set():
            raise Cancelled("CAS read cancelled")

    @contextmanager
    def _open(self, digest):
        self.check()
        hash_, size = digest_parts(digest)
        try:
            shard = os.open(hash_[:2], os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=self.objects_fd)
            try:
                fd = os.open(hash_[2:], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=shard)
            finally:
                os.close(shard)
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_size != size:
                    raise ValueError("Invalid local CAS object type or size: " + digest)
                yield stream
        except OSError as error:
            raise ValueError(
                "Local CAS object unavailable (possibly garbage-collected): " + digest + ": " + str(error)
            ) from error

    @staticmethod
    def _signature(stream):
        info = os.fstat(stream.fileno())
        return repr((info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns))

    def probe_file(self, digest):
        """Check existence, type and declared size without reading the file body."""
        self.file_probes += 1
        with self._open(digest):
            pass

    def read_header(self, digest):
        """Read only the four-byte magic for format detection, without caching a verdict."""
        with self._open(digest) as stream:
            self.file_reads += 1
            return stream.read(4)

    def verify_directory(self, digest):
        with self._verified(digest, directory=True):
            pass

    def blob(self, digest):
        """Verified seekable read-only content. No links, fetching or execution."""
        return self._verified(digest)

    @contextmanager
    def _verified(self, digest, *, directory=False, cached_analysis=False):
        if directory:
            self.directory_verifications += 1
        with self._database_context(), self._open(digest) as stream:
            before = self._signature(stream)
            row = self.db.execute(
                "SELECT signature FROM verified WHERE location=? AND digest=?", (str(self.cas_directory), digest)
            ).fetchone()
            verify = row is None or row[0] != before
            if not directory and (verify or not cached_analysis):
                self.file_reads += 1
            if verify:
                hash_ = hashlib.sha256()
                while chunk := stream.read(1024 * 1024):
                    self.check()
                    hash_.update(chunk)
                if hash_.hexdigest() != digest_parts(digest)[0] or before != self._signature(stream):
                    raise ValueError("CAS object checksum mismatch or concurrent mutation: " + digest)
                self.db.execute(
                    "INSERT OR REPLACE INTO verified VALUES (?, ?, ?)", (str(self.cas_directory), digest, before)
                )
                stream.seek(0)
            yield stream
            self.check()
            if before != self._signature(stream):
                raise ValueError("CAS object changed while reading: " + digest)

    @contextmanager
    def _database_context(self):
        try:
            yield
        except sqlite3.Error as error:
            raise ValueError("CAS index database: " + str(error)) from error

    @database_errors
    def tree(self, digest):
        self.check()
        digest_parts(digest)
        row = self.db.execute("SELECT payload, checksum FROM trees WHERE digest=?", (digest,)).fetchone()
        if row:
            inventory = decode(*row)
            if (
                not isinstance(inventory, dict)
                or not isinstance(inventory.get("directories"), list)
                or (digest not in inventory["directories"] or not isinstance(inventory.get("entries"), list))
            ):
                raise ValueError("Invalid cached CAS tree identity or inventory")
            self.hits += 1
        else:
            inventory = self._walk(digest)
            self.misses += 1
        # Derived metadata must never make a GC'd local artifact look present.
        # Directories are checksum-verified, file presence is checked without
        # reading file bodies. File content is verified on blob()/analyze().
        if len(inventory["entries"]) > MAX_ENTRIES:
            raise ValueError("CAS tree exceeds entry limit")
        for directory in inventory["directories"]:
            self.verify_directory(directory)
            if self._presence is not None:
                self._presence.add(digest, directory, directory=True)
        checked = set()
        for entry in inventory["entries"]:
            self.check()
            if (
                not isinstance(entry, dict)
                or not {"kind", "path", "size", "executable", "link_target"} <= entry.keys()
            ):
                raise ValueError("Invalid cached CAS entry")
            if entry["kind"] != "symlink":
                _, size = digest_parts(entry.get("digest"))
                if entry["kind"] == "file" and (type(entry["size"]) is not int or entry["size"] != size):
                    raise ValueError("Inconsistent cached CAS entry size")
            if entry["kind"] == "file" and entry["digest"] not in checked:
                if self._presence is None:
                    self.probe_file(entry["digest"])
                else:
                    self._presence.add(digest, entry["digest"])
                checked.add(entry["digest"])
        if not row:
            payload, checksum = encode(inventory)
            self.db.execute(
                "INSERT OR REPLACE INTO trees VALUES (?, ?, ?, ?)", (digest, payload, checksum, time.time())
            )
        else:
            self.db.execute("UPDATE trees SET accessed=? WHERE digest=?", (time.time(), digest))
        return inventory["entries"]

    def _walk(self, root):
        entries, directories = [], set()
        pending = [("", root, 0)]
        while pending:
            prefix, digest, depth = pending.pop()
            if depth > MAX_DEPTH or len(entries) > MAX_ENTRIES:
                raise ValueError("CAS tree exceeds depth/entry limit")
            if digest_parts(digest)[1] > MAX_DIRECTORY:
                raise ValueError("CAS Directory exceeds 16 MiB")
            with self._verified(digest, directory=True) as stream:
                try:
                    directory = Directory.FromString(stream.read())
                except DecodeError as error:
                    raise ValueError("Malformed REAPI Directory: " + digest) from error
            directories.add(digest)
            seen = set()
            for kind, nodes in (
                ("file", directory.files),
                ("directory", directory.directories),
                ("symlink", directory.symlinks),
            ):
                for node in nodes:
                    self.check()
                    name = node.name
                    if (
                        not name
                        or name in (".", "..")
                        or "/" in name
                        or any(c in name for c in ("\x00", "\n", "\r"))
                        or name in seen
                    ):
                        raise ValueError("Invalid or duplicate CAS Directory entry: " + repr(name))
                    seen.add(name)
                    path = prefix + "/" + name
                    entry = {"path": path, "kind": kind, "size": 0, "executable": False, "link_target": None}
                    if kind == "symlink":
                        if "\x00" in node.target:
                            raise ValueError("NUL in CAS symlink target")
                        entry.update(link_target=node.target, size=len(node.target))
                    else:
                        child_digest = node.digest.hash + "/" + str(node.digest.size_bytes)
                        digest_parts(child_digest)
                        entry["digest"] = child_digest
                        if kind == "file":
                            entry.update(size=node.digest.size_bytes, executable=node.is_executable)
                        else:
                            pending.append((path, child_digest, depth + 1))
                    entries.append(entry)
                    if len(entries) > MAX_ENTRIES:
                        raise ValueError("CAS tree exceeds entry limit")
        return {"entries": sorted(entries, key=lambda e: e["path"]), "directories": sorted(directories)}

    @database_errors
    def analyze(self, digest, namespace, analyzer):
        """Cache a JSON-serializable analysis; caller versions its parser/options."""
        self.check()
        digest_parts(digest)
        row = self.db.execute(
            "SELECT payload, checksum FROM analyses WHERE digest=? AND namespace=?", (digest, namespace)
        ).fetchone()
        with self._verified(digest, cached_analysis=row is not None) as stream:
            if row:
                result = decode(*row)
                self.analysis_hits += 1
                self.db.execute(
                    "UPDATE analyses SET accessed=? WHERE digest=? AND namespace=?", (time.time(), digest, namespace)
                )
                return result
            result = analyzer(stream)
            payload, checksum = encode(result)
        self.db.execute(
            "INSERT OR REPLACE INTO analyses VALUES (?, ?, ?, ?, ?)",
            (digest, namespace, payload, checksum, time.time()),
        )
        self.analysis_misses += 1
        return result

    @database_errors
    def find(self, pattern, digest=None):
        """Search indexed trees only. This does not claim a live owner or cache state."""
        if digest:
            digest_parts(digest)
        rows = self.db.execute(
            "SELECT digest, payload, checksum FROM trees" + (" WHERE digest=?" if digest else ""),
            (digest,) if digest else (),
        )
        return [
            {"tree_digest": tree, **entry}
            for tree, payload, checksum in rows
            for entry in decode(payload, checksum)["entries"]
            if fnmatch.fnmatchcase(entry["path"], pattern)
        ]

    @database_errors
    def stats(self):
        return {
            "trees": self.db.execute("SELECT count(*) FROM trees").fetchone()[0],
            "analyses": self.db.execute("SELECT count(*) FROM analyses").fetchone()[0],
            "hits": self.hits,
            "misses": self.misses,
            "analysis_hits": self.analysis_hits,
            "analysis_misses": self.analysis_misses,
            "identity_queries": self.identity_queries,
            "shared_tree_reuses": self.shared_tree_reuses,
            "directory_verifications": self.directory_verifications,
            "file_probes": self.file_probes,
            "file_reads": self.file_reads,
        }

    @database_errors
    def prune(self, older_than_days):
        cutoff = time.time() - older_than_days * 86400
        self.db.execute("BEGIN IMMEDIATE")
        try:
            if not check_index(self.db, APPLICATION, SCHEMA, _TABLES):
                raise ValueError("CAS index changed. Keep the original file and choose a new --cas-index path.")
            deleted = {
                table: self.db.execute(f"DELETE FROM {table} WHERE accessed < ?", (cutoff,)).rowcount
                for table in ("trees", "analyses")
            }
            self.db.execute("DELETE FROM verified")
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        return deleted


def load_artifact(index, project, name, expected_key=None):
    """Single-owner convenience API using the same checked batch implementation."""
    from .batch import load_artifacts

    _, entries, identity, error = next(load_artifacts(index, project, [name], {name: expected_key}))
    if error:
        raise ValueError(error)
    return entries, identity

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
"""Operation-local CAS presence evidence and reverse membership for late GC."""

import sqlite3
from contextlib import closing, contextmanager

from bst_tools.core.cancellation import Cancelled

# Limit the disposable membership table independently of the persistent index.
MAX_PAGES = 262144  # 1 GiB with 4 KiB pages


class _StorageError(RuntimeError):
    """Abort the whole scan if SQLite may have rolled back membership data."""


class Presence:
    def __init__(self, index, db):
        self.index = index
        self.db = db
        self.roots = {}
        self.failed = {}
        db.execute("PRAGMA page_size=4096")
        db.execute(f"PRAGMA max_page_count={MAX_PAGES}")
        db.execute("PRAGMA cache_size=-4096")
        # A digest includes the canonical size. A file can have exactly the
        # same bytes as a Directory, but the two checks are not equivalent.
        db.execute(
            "CREATE TABLE members (digest TEXT, directory INTEGER, root INTEGER, "
            "PRIMARY KEY(digest, directory, root)) WITHOUT ROWID"
        )

    def add(self, root, digest, *, directory=False):
        self.index.check()
        try:
            self._record(root, digest, directory)
        except sqlite3.Error as exc:
            raise _StorageError(str(exc)) from exc

    def _record(self, root, digest, directory):
        number = self.roots.setdefault(root, len(self.roots))
        if not directory:
            known = self.db.execute("SELECT 1 FROM members WHERE digest=? AND directory=0 LIMIT 1", (digest,))
            if known.fetchone() is None:
                self.index.probe_file(digest)
        self.db.execute("INSERT OR IGNORE INTO members VALUES (?,?,?)", (digest, directory, number))

    def recheck(self):
        """Report one representative failure per root, including roots sharing a lost object."""
        self.index.check()
        failures = {}
        for digest, directory in self.db.execute("SELECT DISTINCT digest, directory FROM members"):
            self.index.check()
            try:
                if directory:
                    self.index.verify_directory(digest)
                else:
                    self.index.probe_file(digest)
            except Cancelled:
                raise
            except (OSError, ValueError) as exc:
                message = f"CAS object unavailable at end of scan ({digest}): {exc}"
                for (root,) in self.db.execute(
                    "SELECT root FROM members WHERE digest=? AND directory=?", (digest, directory)
                ):
                    self.index.check()
                    failures.setdefault(root, message)
        if failures:
            self.failed = {root: failures[n] for root, n in self.roots.items() if n in failures}
        self.index.check()


@contextmanager
def presence_scan(index):
    """Cover one metadata root or one identity batch. Never span a consumer yield."""
    index.check()
    try:
        with closing(sqlite3.connect("")) as db:
            scan = Presence(index, db)
            previous = index._presence
            index._presence = scan
            try:
                yield scan
                scan.recheck()
            finally:
                index._presence = previous
    except (sqlite3.Error, _StorageError) as exc:
        raise ValueError(f"CAS scan database: {exc}") from exc

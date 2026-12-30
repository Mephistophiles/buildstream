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
"""Reconcile a descriptor-relative metadata walk with the live refs namespace."""

import os
import sqlite3
import stat
from contextlib import closing, contextmanager

from .index import MAX_DEPTH, MAX_DIRECTORY, MAX_ENTRIES

_DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
MAX_NAME_BYTES = 256 * 1024 * 1024


@contextmanager
def _directory(path, *, parent=None):
    fd = os.open(path, _DIRECTORY, dir_fd=parent)
    try:
        yield fd
    finally:
        os.close(fd)


def _stamp(info):
    return repr((info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns))


def read_metadata(parent, name, expected):
    """Check the listing, opened file and completed read against the same identity."""
    if not stat.S_ISREG(expected.st_mode) or expected.st_size > MAX_DIRECTORY:
        raise ValueError("Metadata must be a regular file at most 16 MiB, without symlinks")
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    with os.fdopen(fd, "rb") as stream:
        before = _stamp(expected)
        if _stamp(os.fstat(fd)) != before:
            raise ValueError("Metadata changed before opening")
        data = stream.read(MAX_DIRECTORY + 1)
        if len(data) != expected.st_size or _stamp(os.fstat(fd)) != before:
            raise ValueError("Metadata changed during read")
        return data


class _Limit(Exception):
    pass


def _walk(root, check, error):
    count = size = 0

    def visit(parent, prefix, depth):
        nonlocal count, size
        check()
        if depth > MAX_DEPTH:
            raise _Limit("Metadata directory depth limit exceeded")
        names = []
        with os.scandir(parent) as entries:
            for entry in entries:
                check()
                count += 1
                size += len(os.fsencode(prefix + entry.name))
                if count > MAX_ENTRIES or size > MAX_NAME_BYTES:
                    raise _Limit("Metadata entry or path size limit exceeded")
                names.append(entry.name)
        for name in sorted(names):
            check()
            ref = prefix + name
            try:
                info = os.stat(name, dir_fd=parent, follow_symlinks=False)
                yield ref, parent, name, info
                if stat.S_ISDIR(info.st_mode):
                    with _directory(name, parent=parent) as child:
                        if _stamp(os.fstat(child)) != _stamp(info):
                            error(ref, "Metadata directory changed before opening")
                        else:
                            yield from visit(child, ref + "/", depth + 1)
            except OSError as exc:
                error(ref, exc)

    try:
        yield from visit(root, "", 0)
    except (OSError, _Limit) as exc:
        error(".", exc)


def _record(db, root, index, error):
    for ref, parent, name, info in _walk(root, index.check, error):
        inserted = db.execute("INSERT OR IGNORE INTO refs VALUES (?,?)", (os.fsencode(ref), _stamp(info)))
        if not inserted.rowcount:
            error(ref, "Duplicate metadata entry during scan")
        elif not stat.S_ISDIR(info.st_mode):
            yield ref, parent, name, info


def _reconcile(db, root, index, error):
    # Remove matches from the private manifest. Remaining paths disappeared.
    for ref, _, _, info in _walk(root, index.check, error):
        path = os.fsencode(ref)
        matched = db.execute("DELETE FROM refs WHERE path=? AND stamp=?", (path, _stamp(info)))
        if not matched.rowcount:
            previous = db.execute("DELETE FROM refs WHERE path=?", (path,))
            error(ref, "Metadata changed during scan" if previous.rowcount else "Metadata added during scan")
    for (path,) in db.execute("SELECT path FROM refs"):
        index.check()
        error(os.fsdecode(path), "Metadata disappeared during scan")


@contextmanager
def checked_refs(index, refs, error):
    """Keep a private, disk-backed manifest until the consumer has finished its work."""
    index.check()
    with _directory(refs) as root, closing(sqlite3.connect("")) as db:
        initial = os.fstat(root)
        db.execute("CREATE TABLE refs (path BLOB PRIMARY KEY, stamp TEXT NOT NULL) WITHOUT ROWID")
        with closing(_record(db, root, index, error)) as records:
            yield records
        index.check()
        # Reopen by name. The original descriptor could now point outside the cache.
        try:
            with _directory(refs) as current:
                if not os.path.samestat(initial, os.fstat(current)):
                    error(".", "Metadata root replaced during scan")
                else:
                    _reconcile(db, current, index, error)
                    if _stamp(os.stat(refs, follow_symlinks=False)) != _stamp(initial):
                        error(".", "Metadata root changed during scan")
        except OSError as exc:
            error(".", exc)
        index.check()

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
"""Rank retained artifact variants from a single scan of local BuildStream refs."""

import fnmatch
import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path

from bst_tools.core.json_input import document

from .cache import scan_cache
from .digest import digest_parts
from .index import database_errors


class _Inventory:
    """Keep per-file sets in a disposable SQLite database, outside the shared index."""

    def __init__(self, index, db):
        self.index = index
        self.db = db
        self.trees = {}
        self.sizes = {}
        db.executescript("""
            CREATE TABLE files (tree INTEGER, digest BLOB, size INTEGER, PRIMARY KEY(tree,digest)) WITHOUT ROWID;
            CREATE TABLE package (digest BLOB PRIMARY KEY, size INTEGER) WITHOUT ROWID;
            CREATE TABLE inventory (digest BLOB PRIMARY KEY, size INTEGER, owner INTEGER) WITHOUT ROWID;
        """)

    def tree(self, ref):
        digest = f"{ref.hash}/{ref.size_bytes}"
        digest_parts(digest)
        if digest not in self.trees:
            number = len(self.trees)
            entries = self.index.tree(digest)
            self.db.executemany(
                "INSERT OR IGNORE INTO files VALUES (?,?,?)",
                (
                    (number, bytes.fromhex(entry["digest"][:64]), entry["size"])
                    for entry in entries
                    if entry["kind"] == "file"
                ),
            )
            self.trees[digest] = number
        return self.trees[digest]

    def measure(self, owner, variants):
        # A variant can contain both installed files and a saved build tree.
        # The same blob can occur under many names, versions and packages.
        self.db.execute("DELETE FROM package")
        largest = 0
        for variant in variants:
            self.index.check()
            if variant not in self.sizes:
                self.sizes[variant] = self.db.execute(
                    "SELECT coalesce(sum(size),0) FROM (SELECT DISTINCT digest,size FROM files WHERE tree IN (?,?))",
                    variant,
                ).fetchone()[0]
            largest = max(largest, self.sizes[variant])
        for tree in {tree for pair in variants for tree in pair if tree is not None}:
            self.db.execute("INSERT OR IGNORE INTO package SELECT digest,size FROM files WHERE tree=?", (tree,))
        total = self.db.execute("SELECT coalesce(sum(size),0) FROM package").fetchone()[0]
        self.db.execute(
            "INSERT INTO inventory SELECT digest,size,? FROM package WHERE true "
            "ON CONFLICT(digest) DO UPDATE SET owner=-1",
            (owner,),
        )
        return total, largest


@database_errors
def explore(index, refs_directory=None, *, scope="all", sort="extra", top=20, pattern="*", compare=None):
    """Use only readable local trees. Ref counts, keys and content variants are separate."""
    refs = Path(refs_directory) if refs_directory else index.cas_directory.parent / "artifacts/refs"
    identity = {"cas_directory": str(index.cas_directory), "refs_directory": os.path.realpath(refs), "scope": scope}
    previous = _baseline(compare, identity) if compare else None
    packages = {}
    skipped = 0
    with closing(sqlite3.connect("")) as db:
        inventory = _Inventory(index, db)

        def record(ref, artifact):
            nonlocal skipped
            parts = Path(ref).parts
            if len(parts) != 3:
                raise ValueError("Expected project/element/key artifact reference")
            if artifact.strong_key and not re.fullmatch("[0-9a-f]{64}", artifact.strong_key):
                raise ValueError("Invalid artifact strong key")
            variant = tuple(
                inventory.tree(getattr(artifact, field))
                if scope in ("all", field) and artifact.HasField(field)
                else None
                for field in ("files", "buildtree")
            )
            if variant == (None, None):
                skipped += 1
                return
            name = "/".join(parts[:2])
            item = packages.setdefault(name, {"refs": 0, "keys": set(), "variants": set(), "unkeyed_refs": 0})
            item["refs"] += 1
            if artifact.strong_key:
                item["keys"].add(artifact.strong_key)
            else:
                item["unkeyed_refs"] += 1
            item["variants"].add(variant)

        with scan_cache(index, refs_directory, on_metadata=record) as scan:
            rows = []
            for number, (name, item) in enumerate(sorted(packages.items())):
                total, largest = inventory.measure(number, item["variants"])
                rows.append(
                    {
                        "element": name,
                        "refs": item["refs"],
                        "keys": len(item["keys"]),
                        "strong_keys": sorted(item["keys"]),
                        "unkeyed_refs": item["unkeyed_refs"],
                        "variants": len(item["variants"]),
                        "bytes": total,
                        "largest_bytes": largest,
                        "extra_bytes": total - largest,
                    }
                )
            amounts = dict(db.execute("SELECT owner,sum(size) FROM inventory GROUP BY owner"))
            for number, row in enumerate(rows):
                row["exclusive_bytes"] = amounts.get(number, 0)
    # Filtering must never turn a shared blob into an exclusive one.
    matches = [row for row in rows if fnmatch.fnmatchcase(row["element"], pattern)]
    field = {"extra": "extra_bytes", "exclusive": "exclusive_bytes"}.get(sort, sort)
    matches.sort(key=lambda row: (-row[field], -row["bytes"], row["element"]))
    result = {
        **identity,
        "sort": sort,
        "refs": scan["refs"],
        "without_tree": skipped,
        "packages": len(rows),
        "matched": len(matches),
        "unique_bytes": sum(amounts.values()),
        "shared_bytes": amounts.get(-1, 0),
        "rows": matches[:top],
        "complete": scan["complete"],
        "errors": sorted(scan["errors"], key=lambda e: e["ref"]),
    }
    if previous is not None:
        # A missing object or unreadable ref must never be treated as a removal.
        previous_rows, previous_bytes = previous
        result["comparison"] = None
        if scan["complete"]:
            result["comparison"] = _changes(previous_rows, rows, pattern, top)
            result["comparison"]["unique_bytes_delta"] = result["unique_bytes"] - previous_bytes
    return result


def _baseline(path, current):
    with open(path, "rb") as stream:
        saved = document(stream)
    guidance = "Use a complete bst-cas explore --all --json report from the same cache and scope"
    if (
        not isinstance(saved, dict)
        or saved.get("query") != "explore"
        or type(saved.get("format_version")) is not int
        or saved["format_version"] != 1
        or saved.get("complete") is not True
        or saved.get("errors") != []
        or any(saved.get(field) != current[field] for field in ("cas_directory", "refs_directory", "scope"))
        or not isinstance(saved.get("rows"), list)
        or type(saved.get("unique_bytes")) is not int
        or not 0 <= saved["unique_bytes"] <= 2**63 - 1
        or type(saved.get("packages")) is not int
        or len(saved["rows"]) != saved["packages"]
    ):
        raise ValueError(guidance)
    previous = {}
    for row in saved["rows"]:
        if (
            not isinstance(row, dict)
            or not isinstance(row.get("element"), str)
            or not re.fullmatch(r"[^/]+/[^/]+", row["element"])
            or row["element"] in previous
            or type(row.get("bytes")) is not int
            or not 0 <= row["bytes"] <= 2**63 - 1
            or not isinstance(row.get("strong_keys"), list)
            or not all(isinstance(k, str) and re.fullmatch("[0-9a-f]{64}", k) for k in row["strong_keys"])
            or row["strong_keys"] != sorted(set(row["strong_keys"]))
            or type(row.get("keys")) is not int
            or len(row["strong_keys"]) != row["keys"]
        ):
            raise ValueError(guidance)
        previous[row["element"]] = row
    if (
        not max((row["bytes"] for row in previous.values()), default=0)
        <= saved["unique_bytes"]
        <= sum(row["bytes"] for row in previous.values())
    ):
        raise ValueError(guidance)
    return previous, saved["unique_bytes"]


def _changes(previous, rows, pattern, top):
    now = {row["element"]: row for row in rows}
    changes = []
    for name in previous.keys() | now.keys():
        if not fnmatch.fnmatchcase(name, pattern):
            continue
        before, after = previous.get(name, {}), now.get(name, {})
        old_keys, new_keys = set(before.get("strong_keys", ())), set(after.get("strong_keys", ()))
        delta = after.get("bytes", 0) - before.get("bytes", 0)
        if delta or new_keys != old_keys or not before or not after:
            changes.append(
                {
                    "element": name,
                    "bytes_delta": delta,
                    "state": "appeared" if not before else "disappeared" if not after else "retained",
                    "added_keys": len(new_keys - old_keys),
                    "lost_keys": len(old_keys - new_keys),
                }
            )
    changes.sort(key=lambda row: (-abs(row["bytes_delta"]), row["element"]))
    return {"count": len(changes), "changes": changes[:top]}

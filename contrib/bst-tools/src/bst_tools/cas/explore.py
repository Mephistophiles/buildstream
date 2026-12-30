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
import time
from contextlib import closing
from pathlib import Path

from bst_tools.core.json_input import document

from . import bindings, observation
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

    def tree(self, digest):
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

    def summarize(self, packages):
        rows = []
        for number, (name, item) in enumerate(sorted(packages.items())):
            self.index.check()
            keys = {key for key, _ in item.values() if key}
            variants = {variant for _, variant in item.values()}
            total, largest = self.measure(number, variants)
            rows.append(
                {
                    "element": name,
                    "refs": len(item),
                    "keys": len(keys),
                    "strong_keys": sorted(keys),
                    "unkeyed_refs": sum(not key for key, _ in item.values()),
                    "variants": len(variants),
                    "bytes": total,
                    "largest_bytes": largest,
                    "extra_bytes": total - largest,
                }
            )
        amounts = dict(self.db.execute("SELECT owner,sum(size) FROM inventory GROUP BY owner"))
        for number, row in enumerate(rows):
            row["exclusive_bytes"] = amounts.get(number, 0)
        return rows, amounts


@database_errors
def explore(
    index,
    refs_directory=None,
    *,
    scope="all",
    sort="extra",
    top=20,
    pattern="*",
    compare=None,
    inventory=None,
    capture=None,
    worker=None,
    sequence=None,
):
    """Use only readable local trees. Ref counts, keys and content variants are separate."""
    refs = Path(refs_directory) if refs_directory else index.cas_directory.parent / "artifacts/refs"
    identity = {"cas_directory": str(index.cas_directory), "refs_directory": os.path.realpath(refs), "scope": scope}
    if capture is None and (worker is not None or sequence is not None):
        raise ValueError("--worker and --sequence require --observation")
    if capture is not None:
        observation.validate_capture(worker, sequence)
        capture = bindings.destination(capture, identity)
    output = bindings.destination(inventory, identity) if inventory is not None else None
    previous = _baseline(compare, identity, index.check) if compare else None
    aliases = {} if output or (previous and previous.aliases is not None) else None
    ref_count = 0
    packages = {}
    skipped = 0
    removed = False
    with closing(sqlite3.connect("")) as db:
        content = _Inventory(index, db)

        def record(ref, artifact):
            nonlocal skipped, ref_count
            parts = Path(ref).parts
            if len(parts) != 3:
                raise ValueError("Expected project/element/key artifact reference")
            if artifact.strong_key and not re.fullmatch("[0-9a-f]{64}", artifact.strong_key):
                raise ValueError("Invalid artifact strong key")
            name = "/".join(parts[:2])
            roots = {}
            for field in ("files", "buildtree"):
                if scope in ("all", field) and artifact.HasField(field):
                    tree = getattr(artifact, field)
                    roots[field] = f"{tree.hash}/{tree.size_bytes}"
            variant = tuple(content.tree(roots[f]) if f in roots else None for f in ("files", "buildtree"))
            if aliases is not None:
                ref_count += 1
                if ref_count > bindings.MAX_REFS:
                    raise ValueError("Inventory ref limit exceeded")
                aliases.setdefault(name, {})[parts[2]] = (
                    artifact.strong_key or None,
                    roots.get("files"),
                    roots.get("buildtree"),
                )
            if variant == (None, None):
                skipped += 1
                return
            packages.setdefault(name, {})[ref] = (artifact.strong_key, variant)

        def remove_missing(failed, error):
            nonlocal removed
            missing = {content.trees[root]: reason for root, reason in failed.items() if root in content.trees}
            for name in list(packages):
                item = packages[name]
                for ref in list(item):
                    index.check()
                    for tree in item[ref][1]:
                        if tree in missing:
                            error(ref, missing[tree])
                            removed = True
                            del item[ref]
                            break
                if not item:
                    del packages[name]

        started = time.time_ns()
        with scan_cache(index, refs_directory, on_metadata=record, on_missing=remove_missing) as scan:
            rows, amounts = content.summarize(packages)
        if capture is not None and scan["complete"]:
            finished = time.time_ns()
            if finished < started:
                raise ValueError("Clock moved backwards during observation")
            header = {
                **identity,
                "worker": worker,
                "sequence": sequence,
                "started_ns": started,
                "finished_ns": finished,
            }
            capture_id = observation.save(capture, header, content, packages, sum(amounts.values()))
        if removed:
            # Late GC can also change exclusivity for surviving packages.
            db.execute("DELETE FROM inventory")
            rows, amounts = content.summarize(packages)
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
    if capture is not None and scan["complete"]:
        result["observation"] = {**header, "id": capture_id}
    if previous is not None:
        result["comparison"] = None
    if scan["complete"] and (previous or output):
        current = bindings.Observation({row["element"]: row for row in rows}, result["unique_bytes"], aliases)
        if previous:
            result["comparison"] = _changes(previous, current, pattern, top, scope, index.check)
        if output:
            bindings.save(output, identity, current, index.check)
    return result


def _baseline(path, current, check):
    with open(path, "rb") as stream:
        if bindings.is_inventory(stream):
            return bindings.load(stream, current, check)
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
        check()
        if (
            not isinstance(row, dict)
            or not isinstance(row.get("element"), str)
            or not re.fullmatch(r"[^/]+/[^/]+", row["element"])
            or row["element"] in previous
            or type(row.get("bytes")) is not int
            or not 0 <= row["bytes"] <= 2**63 - 1
            or (
                "exclusive_bytes" in row
                and (type(row["exclusive_bytes"]) is not int or not 0 <= row["exclusive_bytes"] <= row["bytes"])
            )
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
    return bindings.Observation(previous, saved["unique_bytes"])


def _changes(previous, now, pattern, top, scope, check):
    changes = []
    detailed = previous.aliases is not None
    sharing = all("exclusive_bytes" in row for row in previous.rows.values())
    names = previous.aliases.keys() | now.aliases.keys() if detailed else previous.rows.keys() | now.rows.keys()
    for name in names:
        check()
        if not fnmatch.fnmatchcase(name, pattern):
            continue
        before, after = previous.rows.get(name, {}), now.rows.get(name, {})
        delta = after.get("bytes", 0) - before.get("bytes", 0)
        exclusive = after.get("exclusive_bytes", 0) - before.get("exclusive_bytes", 0) if sharing else None
        if detailed:
            old_refs, new_refs = previous.aliases.get(name, {}), now.aliases.get(name, {})
            if old_refs == new_refs and not delta and not exclusive:
                continue
            detail = bindings.changes(old_refs, new_refs, scope)
            was_present, is_present = bool(old_refs), bool(new_refs)
        else:
            old_keys, new_keys = set(before.get("strong_keys", ())), set(after.get("strong_keys", ()))
            if before and after and old_keys == new_keys and not delta and not exclusive:
                continue
            detail = {"added_keys": len(new_keys - old_keys), "lost_keys": len(old_keys - new_keys)}
            was_present, is_present = bool(before), bool(after)
        changes.append(
            {
                "element": name,
                "bytes_delta": delta,
                "exclusive_bytes_delta": exclusive,
                "state": "appeared" if not was_present else "disappeared" if not is_present else "retained",
                **detail,
            }
        )
    changes.sort(key=lambda row: (-abs(row["bytes_delta"]), row["element"]))
    return {
        "unique_bytes_delta": now.unique_bytes - previous.unique_bytes,
        "count": len(changes),
        "changes": changes[:top],
        "bindings_available": detailed,
        "sharing_available": sharing,
    }

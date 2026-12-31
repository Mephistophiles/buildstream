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
"""Private, versioned key-to-tree observations for the local CAS explorer."""

import heapq
import json
import os
import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile

from bst_tools.core.json_input import Budget, decode, records

from .digest import digest_parts

MAX_LINE = 16 * 1024
MAX_BYTES = 128 * 1024 * 1024
MAX_REFS = 200_000
HEADER = {"query": "cas-inventory", "format_version": 1}


@dataclass
class Observation:
    rows: dict
    unique_bytes: int
    # None denotes an aggregate report. An empty inventory still has binding evidence.
    aliases: dict | None = None


def is_inventory(stream):
    """Distinguish a JSON Lines header from a one-line or indented legacy document."""
    line = stream.readline(MAX_LINE + 1)
    stream.seek(0)
    if len(line) > MAX_LINE:
        return False
    try:
        first = decode(line)
    except ValueError:
        return False
    return isinstance(first, dict) and first.get("query") == HEADER["query"]


def destination(path, identity):
    path = Path(path).absolute()
    if path.name == "-" or os.path.lexists(path):
        raise ValueError("Choose a new private inventory file")
    resolved = path.parent.resolve(strict=True) / path.name
    if any(resolved.is_relative_to(identity[k]) for k in ("cas_directory", "refs_directory")):
        raise ValueError("Keep the inventory outside CAS and artifact refs")
    return resolved


def save(path, identity, observation, check):
    """Publish only a complete file, without replacing an earlier observation."""
    budget = Budget(MAX_BYTES)
    with NamedTemporaryFile(dir=path.parent, prefix=".bst-inventory-") as stream:

        def emit(record):
            check()
            line = (json.dumps(record, separators=(",", ":"), sort_keys=True) + "\n").encode()
            if len(line) > MAX_LINE:
                raise ValueError("Inventory record byte limit exceeded")
            budget.charge(len(line))
            stream.write(line)

        emit({**HEADER, **identity})
        count = 0
        for name, aliases in sorted(observation.aliases.items()):
            row = observation.rows.get(name, {})
            emit(
                {
                    "type": "package",
                    "element": name,
                    "bytes": row.get("bytes", 0),
                    "exclusive_bytes": row.get("exclusive_bytes", 0),
                }
            )
            for alias, (key, files, build) in sorted(aliases.items()):
                count += 1
                emit({"type": "ref", "alias": alias, "strong_key": key, "files": files, "buildtree": build})
        emit(
            {
                "type": "end",
                "complete": True,
                "refs": count,
                "packages": len(observation.aliases),
                "unique_bytes": observation.unique_bytes,
            }
        )
        stream.flush()
        check()
        os.link(stream.name, path)


def _count(value):
    return type(value) is int and 0 <= value <= 2**63 - 1


def _name(value):
    return isinstance(value, str) and value not in ("", ".", "..") and "/" not in value and "\0" not in value


def _binding(row, scope):
    if set(row) != {"type", "alias", "strong_key", "files", "buildtree"}:
        raise ValueError("Invalid inventory ref fields")
    key = row["strong_key"]
    if key is not None and (not isinstance(key, str) or not re.fullmatch("[a-f0-9]{64}", key)):
        raise ValueError("Invalid inventory strong key")
    for field in ("files", "buildtree"):
        if row[field] is not None:
            if scope not in ("all", field):
                raise ValueError("Inventory tree outside selected scope")
            digest_parts(row[field])
    return key, row["files"], row["buildtree"]


def load(stream, identity, check):
    """Validate identities, grouping, counts and completion before trusting a baseline."""
    rows, bindings = {}, {}
    aliases = None
    count = 0
    end = None
    for number, row in records(stream, budget=Budget(MAX_BYTES), limit=MAX_LINE, label="CAS inventory"):
        check()
        if not isinstance(row, dict) or end is not None:
            raise ValueError("Invalid or trailing inventory record")
        if number == 1:
            if identity is None:
                # Offline selection never follows paths recorded by the worker.
                identity = {k: row.get(k) for k in ("cas_directory", "refs_directory", "scope")}
                if identity["scope"] not in ("all", "files", "buildtree") or not all(
                    isinstance(identity[k], str) and identity[k] for k in ("cas_directory", "refs_directory")
                ):
                    raise ValueError("Invalid inventory identity")
            if type(row.get("format_version")) is not int or row != {**HEADER, **identity}:
                raise ValueError("Expected inventory v1 from the same cache, refs root and scope")
        elif row.get("type") == "package":
            name = row.get("element")
            if (
                aliases == {}
                or not isinstance(name, str)
                or name.count("/") != 1
                or not all(_name(part) for part in name.split("/"))
                or name in rows
                or not _count(row.get("bytes"))
                or not _count(row.get("exclusive_bytes"))
                or row["exclusive_bytes"] > row["bytes"]
            ):
                raise ValueError("Invalid or duplicate inventory package")
            rows[name] = {"bytes": row["bytes"], "exclusive_bytes": row["exclusive_bytes"]}
            aliases = bindings[name] = {}
        elif row.get("type") == "ref":
            alias = row.get("alias")
            count += 1
            if count > MAX_REFS or aliases is None or not _name(alias) or alias in aliases:
                raise ValueError("Invalid, duplicate or excessive inventory refs")
            aliases[alias] = _binding(row, identity["scope"])
        elif row.get("type") == "end":
            end = row
        else:
            raise ValueError("Unknown inventory record")
    if (
        not end
        or end.get("complete") is not True
        or aliases == {}
        or not _count(end.get("refs"))
        or end["refs"] != count
        or not _count(end.get("packages"))
        or end["packages"] != len(rows)
        or not _count(end.get("unique_bytes"))
    ):
        raise ValueError("Incomplete inventory or inconsistent counts")
    unique = end["unique_bytes"]
    for name, row in rows.items():
        check()
        if row["bytes"] and not any(f or b for _, f, b in bindings[name].values()):
            raise ValueError("Inventory package with bytes but no selected tree")
    shared = unique - sum(r["exclusive_bytes"] for r in rows.values())
    if (
        shared < 0
        or 2 * shared > sum(r["bytes"] - r["exclusive_bytes"] for r in rows.values())
        or any(r["bytes"] - r["exclusive_bytes"] > shared for r in rows.values())
    ):
        raise ValueError("Inconsistent inventory byte totals")
    return Observation(rows, unique, bindings)


def validate_package(package):
    if not isinstance(package, str) or package.count("/") != 1 or not all(_name(p) for p in package.split("/")):
        raise ValueError("Expected PROJECT/NORMALIZED_NAME from the private capture")


def variant_roots(stream, package, key, check):
    """Project only installed roots for one exact strong key after validating the whole capture."""
    validate_package(package)
    aliases = load(stream, None, check).aliases.get(package, {})
    roots = set()
    for strong, files, _ in aliases.values():
        check()
        if strong == key:
            roots.add(digest_parts(files) if files else None)
    return frozenset(roots)


def _by_key(aliases):
    keys = defaultdict(set)
    for key, files, build in aliases.values():
        if key is not None:
            keys[key].add((files, build))
    return keys


def changes(before, after, scope):
    """Compare sets of pairs per key without a cross product of refs or keys."""
    old, new = _by_key(before), _by_key(after)
    retained = old.keys() & new.keys()
    changed = {key for key in retained if old[key] != new[key]}
    added = new.keys() - old.keys()

    def different(i):
        return {k for k in changed if {pair[i] for pair in old[k]} != {pair[i] for pair in new[k]}}

    files, builds = different(0), different(1)
    outputs = {root for _, root, _ in before.values() if root is not None}
    identical = sum(all(root in outputs for root, _ in new[key]) for key in added)
    return {
        "added_keys": len(added),
        "lost_keys": len(old.keys() - new.keys()),
        "added_refs": len(after.keys() - before.keys()),
        "lost_refs": len(before.keys() - after.keys()),
        "rebound_refs": sum(before[a] != after[a] for a in before.keys() & after.keys()),
        "changed_keys": len(changed),
        "changed_key_examples": heapq.nsmallest(3, changed),
        "files_changed_keys": len(files) if scope != "buildtree" else None,
        "buildtree_changed_keys": len(builds) if scope != "files" else None,
        "buildtree_only_keys": len(builds - files) if scope == "all" else None,
        "pairing_only_keys": len(changed - files - builds) if scope == "all" else None,
        "same_output_keys": identical if scope != "buildtree" else None,
    }

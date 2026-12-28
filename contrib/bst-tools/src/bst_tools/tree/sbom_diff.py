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
"""Compare shipped files and root-scoped ELF requirements against a saved inventory."""

import json
import re
from collections import Counter, defaultdict

from bst_tools.core.paths import normalize_path

from .link_map import bounded
from .sbom import inventory_digest, inventory_entry

IDENTITY = ("root", "consumer", "kind", "needed", "inherited_rpath")
UNRESOLVED = {"missing", "ambiguous", "incompatible", "unsupported", "context-dependent"}


def _require(condition):
    if not condition:
        raise ValueError("Invalid or inconsistent bst-sbom v1 baseline")


def _identity(row):
    return row["root"], row["consumer"], row["kind"], row["needed"], tuple(row["inherited_rpath"])


def _validate_baseline(report):
    _require(type(report["format_version"]) is int and report["format_version"] == 1 and report["query"] == "sbom")
    for field in ("files", "requirements", "members", "transforms"):
        _require(isinstance(report[field], list))
    files = {}
    elf = set()
    for row in report["files"]:
        path = row["path"]
        _require(isinstance(path, str) and normalize_path(path) == path and path not in files)
        _require(all(type(row[k]) is int for k in ("uid", "gid", "mode")))
        _require(row["type"] in ("file", "hardlink", "symlink", "fifo", "char", "block", "other"))
        if row["type"] in ("hardlink", "symlink"):
            _require(isinstance(row["target"], str))
        if row["type"] in ("file", "hardlink"):
            _require(re.fullmatch("[0-9a-f]{64}", row["sha256"]) and type(row["elf"]) is bool)
            _require(type(row["size"]) is int and row["size"] >= 0)
            if row["type"] == "file" and row["elf"]:
                elf.add(path)
        files[path] = row
    _require(inventory_digest(files[p] for p in sorted(files)) == report["inventory_sha256"])
    coverage = report["coverage"]
    audit = coverage["elf"]
    missing = coverage["unaudited"]
    _require(isinstance(missing, list) and set(missing) <= elf and len(set(missing)) == len(missing))
    missing = set(missing)
    if audit is None:
        _require(report["profile"] is None and not report["requirements"] and missing == elf)
    else:
        _require(type(audit["complete"]) is bool and isinstance(report["profile"], dict))
    _require(
        type(coverage["unmatched_members"]) is int
        and coverage["unmatched_members"] == sum(row["status"] != "matched" for row in report["members"])
    )
    _require(
        type(coverage["unresolved"]) is int
        and coverage["unresolved"] == sum(row["status"] != "resolved" for row in report["requirements"])
    )
    # Cross-check complete evidence against the ELF metadata, including a root
    # whose last requirement was deleted from a saved report.
    contexts = defaultdict(Counter)
    for root in elf - missing:
        contexts[root, root, ()] = Counter()
    for row in report["requirements"]:
        root, consumer, kind, needed, inherited = _identity(row)
        _require(root in elf and root not in missing and consumer in elf and kind in ("needed", "interpreter"))
        _require(isinstance(row["inherited_rpath"], list) and all(isinstance(s, str) for s in inherited))
        _require(isinstance(needed, str) and needed and row["status"] in UNRESOLVED | {"resolved"})
        _require(isinstance(row["candidates"], list) and isinstance(row["searched"], list))
        if row["status"] == "resolved":
            _require(len(row["candidates"]) == 1 and row["searched"])
        for candidate in row["candidates"]:
            _require(candidate["path"] in elf and isinstance(candidate["links"], list))
        contexts[root, consumer, inherited][kind, needed] += 1
    if audit and audit["complete"]:
        for (_, consumer, _), actual in contexts.items():
            meta = files[consumer]["metadata"]
            _require(isinstance(meta["needed"], list))
            expected = Counter(("needed", name) for name in meta["needed"])
            if meta.get("interpreter"):
                expected["interpreter", meta["interpreter"]] += 1
            _require(expected == actual)


def _unique_keys(items):
    result = dict(items)
    _require(len(result) == len(items))
    return result


def read_baseline(stream):
    try:
        report = json.loads(bounded(stream), object_pairs_hook=_unique_keys)
        _validate_baseline(report)
        return report
    except (KeyError, TypeError, IndexError, AttributeError, RecursionError) as exc:
        raise ValueError("Malformed bst-sbom v1 baseline") from exc


def _index(report, files):
    result = {}
    for row in report["requirements"]:
        key = _identity(row)
        value = {"status": row["status"]}
        if row["status"] == "resolved":
            path = row["candidates"][0]["path"]
            value.update(path=path, sha256=files[path]["sha256"])
        if key in result and result[key] != value:
            raise ValueError("Conflicting outcomes for one ELF requirement")
        result[key] = value
    return result


def compare(before, after):
    old, new = ({row["path"]: inventory_entry(row) for row in report["files"]} for report in (before, after))
    gaps = []
    for side, report in (("baseline", before), ("current", after)):
        coverage = report["coverage"]
        if coverage["unaudited"] or (coverage["elf"] is not None and not coverage["elf"]["complete"]):
            gaps.append(f"{side} ELF coverage incomplete")
    if before["profile"] != after["profile"]:
        gaps.append("loader profiles differ")
    diff = {
        "baseline_sha256": before["inventory_sha256"],
        "baseline_coverage": before["coverage"],
        "added": sorted(new.keys() - old.keys()),
        "removed": sorted(old.keys() - new.keys()),
        "modified": [
            {"path": p, "before": old[p], "after": new[p]} for p in sorted(old.keys() & new.keys()) if old[p] != new[p]
        ],
        "gaps": gaps,
        "requirements": None,
    }
    if gaps:
        return diff

    previous, current = _index(before, old), _index(after, new)
    changes = {
        "new_unresolved": [],
        "resolved": [],
        "removed_unresolved": [],
        "changed_providers": [],
        "persistent_unresolved": 0,
    }
    for key in sorted(previous.keys() | current.keys()):
        left, right = previous.get(key), current.get(key)
        was_bad = left is not None and left["status"] != "resolved"
        is_bad = right is not None and right["status"] != "resolved"
        if was_bad and is_bad:
            changes["persistent_unresolved"] += 1
            continue
        if is_bad:
            group = "new_unresolved"
        elif was_bad:
            group = "resolved" if right else "removed_unresolved"
        elif left and right and left != right:
            group = "changed_providers"
        else:
            continue
        identity = dict(zip(IDENTITY, key))
        identity["inherited_rpath"] = list(identity["inherited_rpath"])
        changes[group].append({**identity, "before": left, "after": right})
    diff["requirements"] = changes
    return diff

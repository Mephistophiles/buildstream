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
"""Validate saved runtime sizes independently of the artifact providers."""

import re
from typing import NamedTuple

from bst_tools.core.json_input import read_json

SKIPPED = ("stack", "junction")
BOUND = ("checkout", "cas", "export")


def full_digest(value):
    return isinstance(value, str) and bool(re.fullmatch("[0-9a-f]{64}", value))


def archive_name(filename):
    return isinstance(filename, str) and bool(re.fullmatch(r"[0-9]+[.]tar", filename))


def measurement_source(record, name, key, skipped=False):
    """Classify the observed identity separately from the graph's claim."""
    invalid = f"Invalid bst-du measurement for {name}"
    if not isinstance(record, dict) or "source" not in record:
        raise ValueError(invalid)
    source = record.get("source")
    if skipped or source == "archive":
        if record != {"source": "skipped" if skipped else "archive"}:
            raise ValueError(invalid)
        return "skipped" if skipped else "unbound_archive"
    if source not in BOUND or record.get("element") != name or "key" not in record:
        raise ValueError(invalid)
    observed = record["key"]
    if (observed is not None and not isinstance(observed, str)) or (key is not None and observed != key):
        raise ValueError(invalid)
    if source == "export":
        if not (
            full_digest(key)
            and archive_name(record.get("archive"))
            and full_digest(record.get("sha256"))
            and type(record.get("size")) is int
            and record["size"] > 0
        ):
            raise ValueError(invalid)
    elif source == "cas":
        tree = record.get("tree")
        if (
            not isinstance(tree, str)
            or not re.fullmatch(r"[0-9a-f]{64}/(0|[1-9][0-9]*)", tree)
            or int(tree.split("/")[1]) > 2**63 - 1
        ):
            raise ValueError(invalid)
    if source != "export" and record.keys() - {"source", "element", "key", "tree"}:
        raise ValueError(invalid)
    return source if full_digest(key) else "unbound_" + source


class Counts(NamedTuple):
    logical: int
    unique: int
    paths: int

    def contains(self, other):
        if self.paths == other.paths:
            return self == other
        return (
            self.paths > other.paths
            and self.logical >= other.logical
            and 0 <= self.unique - other.unique <= self.logical - other.logical
        )


def _counts(value):
    if (
        not isinstance(value, dict)
        or value.get("missing") != []
        or any(
            type(value.get(k)) is not int or value[k] < 0
            for k in (
                "file_bytes",
                "known_file_bytes",
                "content_unique_bytes",
                "known_content_unique_bytes",
                "regular_file_paths",
            )
        )
    ):
        raise ValueError("missing or invalid counts")
    counts = Counts(value["file_bytes"], value["content_unique_bytes"], value["regular_file_paths"])
    if (
        counts.logical != value["known_file_bytes"]
        or counts.unique != value["known_content_unique_bytes"]
        or counts.unique > counts.logical
        or counts.logical > counts.unique * counts.paths
    ):
        raise ValueError("contradictory byte counts")
    return counts


class _Sizes(dict):
    """Keep the public name -> (kind, key, bytes) mapping for API callers."""

    def __init__(self):
        super().__init__()
        self.sources = {}
        self.closures = {}


def read_sizes(path):
    data = read_json(path)
    try:
        return _validate(data)
    except ValueError as exc:
        raise ValueError(f"{path}: invalid bst-du --scope run report: {exc}") from exc


def _validate(data):
    if (
        not isinstance(data, dict)
        or type(data.get("format_version")) is not int
        or data["format_version"] != 1
        or data.get("query") != "size"
        or data.get("scope") != "run"
        or not isinstance(data.get("elements"), list)
        or not isinstance(data.get("roots"), list)
    ):
        raise ValueError("expected runtime size report v1")
    coverage = data.get("coverage")
    if (
        not isinstance(coverage, dict)
        or coverage.get("complete") is not True
        or coverage.get("missing") != []
        or coverage.get("errors") != []
        or type(coverage.get("may_fetch", False)) is not bool
        or ("cas_index" in coverage and not isinstance(coverage["cas_index"], dict))
    ):
        raise ValueError("incomplete coverage")
    total = _counts(data.get("total"))
    sizes = _Sizes()
    skipped = []
    logical = unique = paths = 0
    for row in data["elements"]:
        if not isinstance(row, dict) or "key" not in row:
            raise ValueError("invalid element")
        name, kind, key = row.get("element"), row.get("kind"), row.get("key")
        if (
            not isinstance(name, str)
            or not name
            or name in sizes
            or not isinstance(kind, str)
            or not kind
            or (key is not None and not isinstance(key, str))
        ):
            raise ValueError("invalid or duplicate element")
        own, closure = _counts(row.get("own")), _counts(row.get("closure"))
        if not total.contains(closure) or not closure.contains(own):
            raise ValueError(f"inconsistent closure for {name}")
        if kind in SKIPPED:
            if own.paths:
                raise ValueError(f"unexpected files for skipped {name}")
            skipped.append(name)
        sizes[name] = (kind, key, own.logical)
        sizes.closures[name] = closure
        if "measurement" in row:
            source = measurement_source(row["measurement"], name, key, kind in SKIPPED)
            if kind not in SKIPPED:
                origin = row["measurement"]["source"]
                if ("may_fetch" in coverage and coverage["may_fetch"] != (origin == "checkout")) or (
                    "cas_index" in coverage and origin != "cas"
                ):
                    raise ValueError(f"contradictory measurement coverage for {name}")
            sizes.sources[name] = (sizes[name], source)
        logical += own.logical
        unique += own.unique
        paths += own.paths
    if (
        logical != total.logical
        or paths != total.paths
        or unique < total.unique
        or not isinstance(coverage.get("skipped"), list)
        or not all(isinstance(n, str) for n in coverage["skipped"])
        or sorted(coverage["skipped"]) != sorted(skipped)
    ):
        raise ValueError("inconsistent totals or skipped elements")
    roots = set()
    for row in data["roots"]:
        name = row.get("element") if isinstance(row, dict) else None
        if not isinstance(name, str) or name not in sizes or name in roots:
            raise ValueError("invalid or duplicate root")
        roots.add(name)
        closure = _counts(row.get("closure"))
        if closure != sizes.closures[name] or not closure.contains(_counts(row.get("exclusive"))):
            raise ValueError(f"inconsistent root counts for {name}")
    return sizes

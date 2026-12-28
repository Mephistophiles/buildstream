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
"""Portable graph model and versioned snapshots (no BuildStream imports)."""

import json
import math
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from .storage import atomic_file, load_data, write_data
from .traversal import path_to, walk

DETAIL_FIELDS = ("config", "vars", "env", "public")


def same_value(left, right):
    """Compare snapshot values recursively, preserving scalar types even inside lists."""
    if left is right:
        return True
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(same_value(v, right[k]) for k, v in left.items())
    if isinstance(left, (list, tuple)):
        return len(left) == len(right) and all(same_value(a, b) for a, b in zip(left, right))
    return left == right


def validate_details(details, nodes):
    if not isinstance(details, dict) or set(details) != set(nodes):
        raise ValueError("Snapshot details must cover exactly the graph nodes")

    def valid(value):
        if isinstance(value, dict):
            return all(isinstance(k, str) and valid(v) for k, v in value.items())
        if isinstance(value, list):
            return all(valid(v) for v in value)
        return value is None or type(value) in (str, bool, int) or (type(value) is float and math.isfinite(value))

    for data in details.values():
        if not isinstance(data, dict) or set(data) != set(DETAIL_FIELDS):
            raise ValueError("Invalid snapshot detail fields")
        if not all(isinstance(v, dict) and valid(v) for v in data.values()):
            raise ValueError("Snapshot details require JSON-compatible mappings")


@dataclass
class Graph:
    targets: list[str]
    nodes: dict[str, dict]
    edges: dict[tuple[str, str], frozenset[str]]
    metadata: dict
    details: dict | None = None
    provenance: dict | None = None
    # Optional observation from the same show report as the keys. Never part of graph identity.
    cache_state: dict[str, str] | None = field(default=None, kw_only=True, compare=False)
    # Query context only. Snapshots store declared edge types, never traversal phases.
    scope: str = field(default="all", repr=False, compare=False, kw_only=True)

    @property
    def format_version(self):
        return 3 if self.provenance is not None else 2 if self.details is not None else 1

    def edge_evidence(self, parent, child):
        origins = (self.provenance or {}).get(parent, {}).get("dependency_origins", {})
        return {
            "from": parent,
            "to": child,
            "types": sorted(self.edges[parent, child]),
            "origin": origins.get(child),
        }

    def adjacency(self, reverse=False):
        result = {name: [] for name in self.nodes}
        for (parent, child), kinds in sorted(self.edges.items()):
            if reverse:
                parent, child = child, parent
            result[parent].append((child, kinds))
        return result

    def scoped(self, scope):
        if scope == "all":
            return self
        edges = {}
        states = walk(self.adjacency(), self.targets, scope, edges=edges)
        included = {name for name, _ in states}
        return Graph(
            self.targets,
            {n: self.nodes[n] for n in included},
            edges,
            self.metadata,
            {n: self.details[n] for n in included} if self.details is not None else None,
            {n: self.provenance[n] for n in included} if self.provenance is not None else None,
            cache_state={n: self.cache_state[n] for n in included} if self.cache_state is not None else None,
            scope=scope,
        )

    def paths_to(self, destination):
        """One shortest path per root, preserving its phase in a shared view."""
        adjacency = self.adjacency()
        paths = []
        for root in self.targets:
            parents = walk(adjacency, [root], self.scope, destination=destination)
            path = path_to(parents, destination, self.scope)
            if path:
                paths.append(path)
        return paths

    def as_dict(self):
        result = {
            "format_version": self.format_version,
            "targets": sorted(set(self.targets)),
            "metadata": self.metadata,
            "nodes": {name: self.nodes[name] for name in sorted(self.nodes)},
            "edges": [
                {"from": parent, "to": child, "types": sorted(kinds)}
                for (parent, child), kinds in sorted(self.edges.items())
            ],
        }
        if self.cache_state is not None:
            result["cache_state"] = self.cache_state
        if self.details is not None:
            result["details"] = self.details
        if self.provenance is not None:
            result["provenance"] = self.provenance
        return result

    @classmethod
    def from_dict(cls, data):
        return cls._from_dict(data, decoded=False)

    @classmethod
    def _from_dict(cls, data, *, decoded):
        if (
            not isinstance(data, dict)
            or type(data.get("format_version")) is not int
            or data["format_version"] not in (1, 2, 3)
        ):
            raise ValueError("Unsupported snapshot format (expected version 1, 2 or 3)")
        targets, nodes, records = data.get("targets"), data.get("nodes"), data.get("edges")
        if not isinstance(nodes, dict) or not nodes or not all(isinstance(n, str) and n for n in nodes):
            raise ValueError("Snapshot requires named nodes")
        if (
            not isinstance(targets, list)
            or not targets
            or any(not isinstance(t, str) or t not in nodes for t in targets)
        ):
            raise ValueError("Snapshot targets must refer to existing nodes")
        fields = {"kind", "key", "source_info", "workspace"}
        for node in nodes.values():
            if not isinstance(node, dict) or set(node) != fields:
                raise ValueError("Invalid snapshot node fields")
            if not isinstance(node["kind"], str) or not isinstance(node["workspace"], bool):
                raise ValueError("Invalid node kind or workspace")
            if node["key"] is not None and not isinstance(node["key"], str):
                raise ValueError("Invalid node key")
            if node["source_info"] is not None and not isinstance(node["source_info"], list):
                raise ValueError("Invalid source information")
        if not isinstance(records, list) or not isinstance(data.get("metadata"), dict):
            raise ValueError("Invalid snapshot edges or metadata")
        edges = {}
        # Reuse canonical node names and the three possible immutable role sets.
        names = {name: name for name in nodes}
        roles = {}
        for edge in records:
            if not isinstance(edge, dict) or set(edge) != {"from", "to", "types"}:
                raise ValueError("Invalid edge")
            parent, child, kinds = edge["from"], edge["to"], edge["types"]
            if not isinstance(parent, str) or not isinstance(child, str) or parent not in nodes or child not in nodes:
                raise ValueError("Edge refers to missing node")
            if not isinstance(kinds, list) or not kinds or any(k not in ("build", "run") for k in kinds):
                raise ValueError("Invalid edge types")
            if (parent, child) in edges:
                raise ValueError("Duplicate edge")
            types = frozenset(kinds)
            edges[names[parent], names[child]] = roles.setdefault(types, types)
        details = data.get("details")
        if data["format_version"] >= 2:
            validate_details(details, nodes)
        elif "details" in data:
            raise ValueError("Snapshot details require format version 2")
        provenance = data.get("provenance")
        if data["format_version"] == 3:
            from .provenance import validate_snapshot_provenance

            validate_snapshot_provenance(provenance, nodes, details, decoded=decoded)
        elif "provenance" in data:
            raise ValueError("Snapshot provenance requires format version 3")
        states = data.get("cache_state")
        if "cache_state" in data and (
            not isinstance(states, dict)
            or states.keys() != nodes.keys()
            or any(not isinstance(value, str) or not value.strip() for value in states.values())
        ):
            raise ValueError("Snapshot cache_state must contain one state per element")
        return cls(sorted(set(targets)), nodes, edges, data["metadata"], details, provenance, cache_state=states)


def snapshot_window(paths, days):
    """Do not infer observation times from mtimes, which change when downloading CI artifacts."""
    paths = [str(p) for p in paths]
    dates = []
    for path in paths:
        prefix = Path(path).name[:10]
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", prefix):
            if days is not None:
                raise ValueError("--days requires filenames starting with YYYY-MM-DD")
            dates = []
            break
        dates.append(date.fromisoformat(prefix))
    if dates != sorted(dates):
        raise ValueError("Supply snapshots in chronological order, oldest first")
    if days is not None and dates:
        count = sum((dates[-1] - d).days <= days for d in dates)
        paths, dates = paths[-count:], dates[-count:]
    return paths, (dates[-1] - dates[0]).days if dates else None


def read_snapshot(path, *, level="full"):
    """Read a snapshot. Packed inputs may skip unused history or all resolved inputs."""
    graph = Graph._from_dict(load_data(path, level), decoded=True)
    # Monolithic JSON must be parsed and validated in full, but a long
    # series need not retain its unused fields while reading the next file.
    if level != "full":
        graph.provenance = None
    if level == "graph":
        graph.details = None
    return graph


def write_snapshot(graph, path, *, storage=None):
    write_data(graph.as_dict(), path, storage)


def write_json(data, path):
    with atomic_file(path, binary=False) as stream:
        json.dump(data, stream, ensure_ascii=False, sort_keys=True, indent=2)
        stream.write("\n")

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
"""Offline byte containment. Occurrences and possible producers are separate from transport identity."""

import heapq
from collections import defaultdict, deque

from bst_tools.core.json_input import Budget

from . import nested_tar
from .nested_tar import Limits, Stop
from .release import _paths, read_release


def identity(row):
    return row["sha256"], row["size"]


def ref(key):
    return f"{key[0]}:{key[1]}"


class Graph:
    def __init__(self, limits):
        self.limits = limits
        self.nodes = {}
        self.outputs = {}
        self.members = {}
        self.probes = {}
        self.gaps = set()
        self.stops = []
        self.omitted = 0

    def stop(self, reason, key, path=None):
        self.gaps.add(key)
        if len(self.stops) < self.limits.paths:
            self.stops.append({"reason": reason, "node": ref(key), "path": path})
        else:
            self.omitted += 1

    def indexed_inventory(self, digest, report):
        # Charge all entries, including symlinks, in the same order as the
        # reference scan. Index.project replaces the cutoff with actual rows.
        key = identity(report["transport"])
        count = report["entries"]
        cutoff = min(count, self.limits.entries - self.limits.used_entries)
        try:
            if count:
                self.limits.check()
            self.limits.used_entries += cutoff
            if count > cutoff:
                self.stop("entry-limit", key)
        except Stop as exc:
            self.stop(str(exc), key)
            cutoff = 0
        self.members[key] = (digest, cutoff)

    def inventory(self, digest, report):
        key = identity(report["transport"])
        rows = []
        try:
            for index, row in enumerate(report["files"]):
                self.limits.entry()
                if row["type"] == "file":
                    rows.append((index, row["path"], identity(row)))
        except Stop as exc:
            self.stop(str(exc), key)
        self.members[key] = (digest, rows)

    def bind(self, outputs):
        for output in outputs:
            key = identity(output["transport"])
            self.outputs[output["id"]] = key
            node = self.nodes.setdefault(
                key,
                {
                    "transport": output["transport"],
                    "outputs": [],
                    "inventory_sha256": output["inventory_sha256"],
                    "report_sha256": output["report"]["sha256"],
                    "source": "report" if key in self.members else "missing",
                },
            )
            if (
                node["inventory_sha256"] != output["inventory_sha256"]
                or node["report_sha256"] != output["report"]["sha256"]
            ):
                raise ValueError("Conflicting inventories for identical transport bytes")
            node["outputs"].append(output["id"])

    def scan(self, artifacts):
        """Queue only byte slices from validated parents, once per transport."""
        limits = self.limits
        queue = deque()
        scheduled = set()
        for name, path in artifacts.items():
            key = self.outputs[name]
            try:
                raw = nested_tar.read_root(path, self.nodes[key]["transport"], limits)
            except Stop as exc:
                self.stop(str(exc), key)
                continue
            if key not in scheduled:
                scheduled.add(key)
                queue.append((key, raw, 0))

        while queue:
            key, raw, depth = queue.popleft()
            try:
                rows = nested_tar.inspect(raw, limits)
            except Stop as exc:
                self.probes[key] = str(exc)
                if key in self.nodes:
                    self.stop(str(exc), key)
                continue
            node = self.nodes.setdefault(
                key,
                {
                    "transport": {"sha256": key[0], "size": key[1]},
                    "outputs": [],
                    "inventory_sha256": None,
                    "report_sha256": None,
                    "source": "scan",
                },
            )
            if key not in self.members:
                node["source"] = "scan"
                self.members[key] = (None, [(i, path, child) for i, path, child, _ in rows])
            else:
                declared = {path: child for _, path, child in self.members[key][1]}
                if declared != {path: child for _, path, child, _ in rows}:
                    raise ValueError("Scanned archive contradicts its release inventory")
            for _, path, child, body in rows:
                if child in scheduled:
                    continue
                hint = nested_tar.candidate(path, body)
                if not hint and child not in self.nodes:
                    continue
                if depth >= limits.depth:
                    self.stop("depth-limit", key, path)
                    continue
                if len(scheduled) >= limits.paths + len(artifacts):
                    self.stop("path-limit", key, path)
                    continue
                try:
                    limits.charge(len(body))
                except Stop as exc:
                    self.stop(str(exc), key, path)
                    continue
                scheduled.add(child)
                queue.append((child, body, depth + 1))

    def edges(self, reverse):
        links = defaultdict(list)
        for key, node in self.nodes.items():
            if node.get("report_sha256") and node["source"] != "report":
                self.stop("missing-report", key)
        for parent, (digest, rows) in self.members.items():
            for index, path, child in rows:
                try:
                    self.limits.check()
                except Stop as exc:
                    self.stop(str(exc), parent, path)
                    return links
                if child not in self.nodes:
                    reason = self.probes.get(child) or nested_tar.candidate(path)
                    if reason:
                        self.stop(reason, parent, path)
                    continue
                evidence = {"kind": "report" if digest else "scan", "sha256": digest or parent[0], "index": index}
                hop = {"parent": ref(parent), "child": ref(child), "path": path, "evidence": evidence}
                start, end = (child, parent) if reverse else (parent, child)
                links[start].append((end, hop))
        return links

    def _distances(self, links, target):
        # When a frontier must be trimmed, keep the branches with the
        # shortest remaining route to the requested target, regardless of
        # member order. Compute distances once in the opposite direction.
        if target is None:
            return {}
        parents = defaultdict(set)
        for node, edges in links.items():
            self.limits.check()
            for child, _ in edges:
                parents[child].add(node)
        distance = {target: 0}
        queue = deque([target])
        while queue:
            self.limits.check()
            current = queue.popleft()
            for parent in parents[current]:
                if parent not in distance:
                    distance[parent] = distance[current] + 1
                    queue.append(parent)
        return distance

    def walk(self, start, reverse, target):
        links = self.edges(reverse)
        limits = self.limits
        paths = []
        key = start
        try:
            distance = self._distances(links, target)
            frontier = [(start, (start,), [])]
            while frontier:
                following = []
                serial = 0
                for position, (key, trail, hops) in enumerate(frontier):
                    limits.check()
                    if key == target and hops:
                        stop = "target"
                    elif not links[key]:
                        incomplete = bool(self.gaps) if reverse else key in self.gaps
                        stop = "partial" if incomplete else "no-known-parent" if reverse else "leaf"
                    elif len(hops) >= limits.depth:
                        stop = "depth-limit"
                        self.stop(stop, key)
                    else:
                        stop = "partial"
                        for end, hop in links[key]:
                            limits.check()
                            if end in trail:
                                self.stop("cycle", key, hop["path"])
                                continue
                            # The worst candidate is at the head of the heap.
                            # Tie-break by encounter order, preserving repeated files.
                            serial += 1
                            rank = -distance.get(end, len(self.nodes) + 1)
                            item = (rank, -serial, end, trail, hops, hop)
                            if len(following) >= limits.paths:
                                removed = heapq.heappushpop(following, item)
                                self.stop("path-limit", removed[3][-1], removed[-1]["path"])
                                if removed is item:
                                    continue
                            else:
                                heapq.heappush(following, item)
                            stop = "continues"
                    if hops and (target is None or key == target):
                        paths.append({"end": ref(key), "hops": hops, "stop": stop})
                        if len(paths) == limits.paths:
                            if following or position + 1 < len(frontier):
                                self.stop("path-limit", key)
                            return paths
                frontier = [
                    (end, (*trail, end), [*hops, hop])
                    for _, _, end, trail, hops, hop in sorted(following, reverse=True)
                ]
        except Stop as exc:
            self.stop(str(exc), key)
        return paths


def query(directory, start, *, reverse=False, target=None, artifacts=(), expected=None, limits=None, index=None):
    limits = limits or Limits()
    graph = Graph(limits)
    manifest, digest = read_release(
        directory,
        Budget(),
        expected,
        on_report=graph.indexed_inventory if index else graph.inventory,
        allow_missing=True,
        index=index,
    )
    graph.bind(manifest["outputs"])
    if start not in graph.outputs or (target is not None and target not in graph.outputs):
        raise ValueError("Unknown release output ID")
    if index:
        index.project(graph, full=bool(artifacts))
    graph.scan(_paths(artifacts, manifest["outputs"], "artifact"))
    paths = graph.walk(graph.outputs[start], reverse, graph.outputs.get(target))
    groups = defaultdict(list)
    for key, node in graph.nodes.items():
        if node["inventory_sha256"] and node["source"] == "report":
            groups[node["inventory_sha256"]].append(ref(key))
    builds = {row["id"]: row for row in manifest["builds"]}
    producers = {}
    for output in manifest["outputs"]:
        build = builds[output["build"]]
        producers[output["id"]] = {
            "build": output["build"],
            "slot": output["slot"],
            "repository": build["repository"],
            "revision": build["revision"],
            "architecture": build["architecture"],
        }
    complete = not graph.stops
    return {
        "query": "sbom-containment",
        "format_version": 1,
        "manifest_sha256": digest,
        "release": manifest["release"],
        "provenance": manifest["provenance"],
        "producers": producers,
        "direction": "containers" if reverse else "contents",
        "start": start,
        "target": target,
        "nodes": {ref(key): node for key, node in graph.nodes.items()},
        "same_inventory": [group for group in groups.values() if len(group) > 1],
        "paths": paths,
        "result": "found" if paths else "no-match-in-scope" if complete else "unknown",
        "coverage": {
            "complete": complete,
            "stops": graph.stops,
            "omitted": graph.omitted,
            "entries": limits.used_entries,
            "limits": limits.describe(),
            "expanded_bytes": limits.used_bytes,
            "scan_nested": bool(artifacts),
        },
    }


def render(result):
    nodes = result["nodes"]

    def label(key):
        names = nodes[key]["outputs"]
        if not names:
            return "tar " + key[:16]
        if len(names) > 4:
            return " | ".join(names[:4]) + f" (+{len(names) - 4} more)"
        return " | ".join(names)

    lines = [f"Release {result['release']}   {result['direction']} of {result['start']}   {result['result']}"]
    reverse = result["direction"] == "containers"
    for index, path in enumerate(result["paths"], 1):
        lines.append(f"  Witness {index}   {path['stop']}")
        for hop in path["hops"]:
            a, b = label(hop["parent"]), label(hop["child"])
            witness = hop["evidence"]
            route = f"{b} inside {a}" if reverse else f"{a} contains {b}"
            lines.append(
                f"    {route} at {hop['path']!r}  [{witness['kind']} {witness['sha256'][:16]} #{witness['index']}]"
            )
    for group in result["same_inventory"]:
        lines.append("  Same inventory, different archives   " + ", ".join(map(label, group)))
    for node in nodes.values():
        if len(node["outputs"]) > 1:
            lines.append("  Possible producers of " + node["transport"]["sha256"][:16])
            for name in node["outputs"]:
                source = result["producers"][name]
                lines.append(f"    {name}   {source['repository']}   {source['architecture']}   {source['build']}")
    coverage = result["coverage"]
    if not coverage["complete"]:
        lines.append("Partial coverage. Missing paths remain unknown.")
        for item in coverage["stops"]:
            path = " at " + repr(item["path"]) if item["path"] else ""
            lines.append(f"  {item['reason']}   {label(item['node'])}{path}")
        if coverage["omitted"]:
            lines.append(f"  {coverage['omitted']} additional stops omitted")
    lines.append("Output IDs identify possible sources of identical bytes. Scope is limited to supplied evidence.")
    return "\n".join(lines)

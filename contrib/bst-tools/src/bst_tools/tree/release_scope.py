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
"""Pinned local collections of release manifests. No paths or refs are resolved from metadata."""

import hashlib
from collections import Counter, defaultdict

from bst_tools.core.json_input import Budget, bounded, decode

from .containment import Graph, identity
from .nested_tar import Stop
from .release import StaleReport, _open, _paths, read_release
from .release_metadata import declarations
from .release_records import fields, relative, require, revision, sha, token


def _description(name, manifest, digest):
    builds = {row["id"]: row for row in manifest["builds"]}
    expected = []
    for output in manifest["outputs"]:
        build = builds[output["build"]]
        expected.append(
            {
                "id": output["id"],
                **{k: build[k] for k in ("repository", "revision", "architecture", "configuration")},
            }
        )
    return {"id": name, "manifest_sha256": digest, "release": manifest["release"], "outputs": expected}


def make_scope(bundles):
    """Freeze an explicit collection. Keep the paths outside its portable record."""
    budget = Budget()
    rows = []
    names, seen = set(), set()
    require(bundles, "supply at least one --bundle ID DIR")
    for name, directory in bundles:
        token(name, "bundle ID")
        require(name not in names, "duplicate bundle ID")
        names.add(name)
        manifest, digest = read_release(directory, budget, None)
        require(digest not in seen, "duplicate manifest")
        seen.add(digest)
        rows.append(_description(name, manifest, digest))
    return {"query": "sbom-release-scope", "format_version": 1, "bundles": rows}


def _read_scope(path, budget):
    with _open(path) as stream:
        data = bounded(stream, budget)
    scope = decode(data)
    fields(scope, ("query", "format_version", "bundles"))
    require(scope["query"] == "sbom-release-scope", "scope kind")
    require(type(scope["format_version"]) is int and scope["format_version"] == 1, "scope version")
    require(isinstance(scope["bundles"], list) and scope["bundles"], "scope bundles")
    names = set()
    for bundle in scope["bundles"]:
        fields(bundle, ("id", "manifest_sha256", "release", "outputs"))
        token(bundle["id"], "bundle ID")
        require(bundle["id"] not in names, "duplicate bundle ID")
        names.add(bundle["id"])
        token(bundle["release"], "release")
        sha(bundle["manifest_sha256"])
        require(isinstance(bundle["outputs"], list) and bundle["outputs"], "expected outputs")
        outputs = set()
        for row in bundle["outputs"]:
            fields(row, ("id", "repository", "revision", "architecture", "configuration"))
            for key in ("id", "architecture", "configuration"):
                token(row[key], key)
            require(row["id"] not in outputs, "duplicate expected output")
            outputs.add(row["id"])
            relative(row["repository"], "expected repository")
            revision(row["revision"])
    return scope["bundles"], hashlib.sha256(data).hexdigest()


def _mismatch(expected, actual):
    if expected["release"] != actual["release"]:
        return "release-mismatch"
    outputs = {o["id"]: o for o in actual["outputs"]}
    if outputs.keys() != {o["id"] for o in expected["outputs"]}:
        return "output-mismatch"
    for row in expected["outputs"]:
        found = outputs[row["id"]]
        for key in ("repository", "revision", "architecture", "configuration"):
            if row[key] != found[key]:
                return key + "-mismatch" if key in ("repository", "revision") else "variant-mismatch"
    if expected["manifest_sha256"] != actual["manifest_sha256"]:
        return "stale-manifest"
    return None


class Collection:
    def __init__(self, limits, index=None):
        self.index = index
        self.graph = Graph(limits)
        self.outputs = {}
        self.build_metadata = {}
        self.complete_inventories = set()
        self.inputs = {}
        self.bundles = []
        self.by_build = defaultdict(list)
        self.gaps = []
        self.omitted = 0
        self.occurrences = set()

    def gap(self, reason, record, path=None):
        if len(self.gaps) < self.graph.limits.paths:
            self.gaps.append({"reason": reason, "record": record, "path": path})
        else:
            self.omitted += 1

    def load(self, path, bundles):
        self.budget = budget = Budget()
        expected, self.digest = _read_scope(path, budget)
        supplied = _paths(bundles, expected, "bundle")
        seen = set()
        for item in expected:
            name = item["id"]
            entry = dict(item, status="missing", reason="missing-repository")
            self.bundles.append(entry)
            if name in supplied:
                if item["manifest_sha256"] in seen:
                    entry.update(status="duplicate", reason="duplicate-manifest")
                else:
                    self._collect(entry, supplied[name], budget)
                    if entry["status"] == "imported":
                        seen.add(item["manifest_sha256"])
            if entry["reason"]:
                self.gap(entry["reason"], name)
        self._resolve()
        return self

    def _collect(self, entry, directory, budget):
        # Keep a failed bundle's already streamed reports out of the graph.
        local = Graph(self.graph.limits)
        name = entry["id"]
        try:
            manifest, digest = read_release(
                directory,
                budget,
                None,
                on_report=local.indexed_inventory if self.index else local.inventory,
                allow_missing=True,
                index=self.index,
            )
        except FileNotFoundError:
            entry.update(reason="missing-bundle")
            return
        except StaleReport:
            entry.update(status="stale", reason="stale-report")
            return
        except (OSError, ValueError):
            entry.update(status="rejected", reason="invalid-bundle")
            return
        entry["actual_sha256"] = digest
        reason = _mismatch(entry, _description(name, manifest, digest))
        if reason:
            entry.update(status="stale", reason=reason)
            return
        builds = {b["id"]: b for b in manifest["builds"]}
        pending = {}
        occurrences = set()
        for row in manifest["outputs"]:
            build = builds[row["build"]]
            occurrence = (
                build["repository"],
                build["revision"],
                build["source"],
                entry["release"],
                build["architecture"],
                build["configuration"],
                build["producer"],
                build["run"],
                build["attempt"],
                row.get("element"),
                row["slot"],
            )
            if occurrence in self.occurrences or occurrence in occurrences:
                entry.update(status="duplicate", reason="duplicate-occurrence")
                return
            occurrences.add(occurrence)
            key = name + ":" + row["id"]
            pending[key] = {
                **row,
                "id": key,
                "build": name + ":" + build["id"],
                "release": entry["release"],
                "manifest_sha256": digest,
                **{k: v for k, v in build.items() if k not in ("id", "snapshot", "tools")},
            }
        # Keep each accepted build's declarations once even for many output slots.
        for local_id, build in builds.items():
            if metadata := declarations(build):
                self.build_metadata[name + ":" + local_id] = metadata
        self.occurrences.update(occurrences)
        entry.update(status="imported", reason=None)
        for output in pending.values():
            key = output["id"]
            self.by_build[output["build"]].append(key)
            if not output["revision"] or output["source_state"] != "clean":
                self.gap("uncertain-source", key)
            transport = identity(output["transport"])
            if transport not in local.members:
                self.gap("missing-report", key)
            elif transport not in local.gaps:
                self.complete_inventories.add(key)
        self.outputs.update(pending)
        for transport, inventory in local.members.items():
            # A later duplicate may hit the shared entry limit. Keep the first inventory.
            self.graph.members.setdefault(transport, inventory)
        self.graph.bind(pending.values())
        for stop in local.stops:
            self.gap(stop["reason"], stop["node"], stop["path"])
        self.omitted += local.omitted
        for row in manifest["inputs"]:
            key = name + ":" + row["id"]
            self.inputs[key] = {**row, "build": name + ":" + row["build"], "id": key}

    def _resolve(self):
        versions = defaultdict(list)
        for key, output in self.outputs.items():
            versions[output["repository"], output["release"], output["revision"]].append(key)
        for key, row in self.inputs.items():
            candidates = versions.get((row["repository"], row["release"], row["revision"]), ())
            try:
                self.graph.limits.check()
                reason, source = self._match(row, candidates)
            except Stop as exc:
                reason, source = str(exc), None
            row.update(resolution=reason or "resolved", source=source)
            if reason:
                self.gap(reason, key)

    def _candidates(self, keys):
        for key in keys:
            self.graph.limits.check()
            yield key

    def _match(self, row, candidates):
        if not row["revision"]:
            return ("moving-ref" if row.get("ref") else "unresolved-revision"), None
        if not candidates:
            return "unresolved-reference", None
        for field, reason in (
            ("manifest_sha256", "stale-reference"),
            ("output", "output-mismatch"),
            ("architecture", "variant-mismatch"),
            ("configuration", "variant-mismatch"),
        ):
            if field in row:
                candidates = [
                    key
                    for key in self._candidates(candidates)
                    if (key.split(":")[1] if field == "output" else self.outputs[key][field]) == row[field]
                ]
                if not candidates:
                    return reason, None
        matches = [key for key in self._candidates(candidates) if self.outputs[key]["transport"] == row["expected"]]
        if not matches:
            return "digest-mismatch", None
        if len(matches) > 1:
            return "ambiguous-output", None
        if self.outputs[matches[0]]["source_state"] != "clean":
            return "uncertain-source", None
        return None, matches[0]

    def coverage(self):
        counts = Counter(b["status"] for b in self.bundles)
        return {
            "complete": not self.gaps and not self.omitted,
            "expected": len(self.bundles),
            "counts": {k: counts[k] for k in ("imported", "duplicate", "stale", "rejected", "missing")},
            "gaps": self.gaps,
            "omitted": self.omitted,
            "entries": self.graph.limits.used_entries,
            "expanded_bytes": self.graph.limits.used_bytes,
            "limits": self.graph.limits.describe(),
        }

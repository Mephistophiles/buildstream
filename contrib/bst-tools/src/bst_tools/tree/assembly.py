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
"""Replay ordered writes before traversing surviving, path-specific release edges."""

from collections import defaultdict

from bst_tools.core.json_input import bounded, decode
from bst_tools.core.paths import normalize_path

from .assembly_evidence import Analysis, Observation, compare_control
from .containment import identity
from .nested_tar import Stop
from .release import _identity, _open, _paths
from .release_records import digest_size, fields, require, sha, token


def _file(row):
    path = row["path"]
    require(isinstance(path, str) and path != "/" and normalize_path(path) == path, "absolute assembly path")
    digest_size({"sha256": row["sha256"], "size": row["size"]})


def _validate(step, expected):
    fields(step, ("operation", "output", "sources"), ("linked_sha256", "destination"))
    op = step["operation"]
    require(op in ("copy", "exclude", "link", "transform"), "assembly operation")
    output = step["output"]
    require(isinstance(output, str) and output in expected, "assembly output outside scope")
    require(("destination" in step) == (op != "exclude"), "assembly destination")
    if op != "exclude":
        fields(step["destination"], ("path", "sha256", "size"))
        _file(step["destination"])
    require(("linked_sha256" in step) == (op == "link"), "link output digest")
    if op == "link":
        sha(step["linked_sha256"])
    sources = step["sources"]
    require(isinstance(sources, list) and sources and (op == "link" or len(sources) == 1), "assembly sources")
    for source in sources:
        fields(source, ("input", "path", "sha256", "size"), ("action", "archive"))
        _file(source)
        name = source["input"]
        require(isinstance(name, str) and name.count(":") == 1, "scoped input ID")
        alias, local = name.split(":")
        token(local, "input ID")
        require(alias == output.split(":")[0], "input outside consuming bundle")
        require(("archive" in source) == (op == "link"), "map archive spelling")
        if op == "link":
            archive = source["archive"]
            require(isinstance(archive, str) and archive and "\0" not in archive, "map archive spelling")
        if "action" in source:
            require(op != "exclude" and type(source["action"]) is int and source["action"] > 0, "trace action")


class Assembly:
    def __init__(self, scope, path, *, attachments, traces, controls, upstream, source_path, member):
        self.scope = scope
        self.limits = scope.graph.limits
        self.upstream = upstream
        self.member = member
        self.source_path = source_path
        self.links = defaultdict(list)
        self.writes = set()
        self.files = {key: {path: data for _, path, data in rows} for key, (_, rows) in scope.graph.members.items()}
        with _open(path) as stream:
            raw = bounded(stream, scope.budget)
        plan = decode(raw)
        fields(plan, ("format_version", "scope_sha256", "steps"))
        require(type(plan["format_version"]) is int and plan["format_version"] == 1, "assembly version")
        require(plan["scope_sha256"] == scope.digest, "stale assembly scope")
        steps = plan["steps"]
        require(isinstance(steps, list) and steps, "assembly steps")
        self.report = {
            "manifest": _identity(raw),
            "history": [],
            "survival": [],
            "controls": {},
            "member": member,
            "source_path": source_path,
        }
        outputs = scope.outputs.values()
        self.reports = {
            key: Analysis(file, scope.outputs[key], scope.budget)
            for key, file in _paths(attachments, outputs, "assembly report").items()
        }
        self.report["profiles"] = {key: analysis.profile for key, analysis in self.reports.items()}
        self.traces = {
            key: Observation(file, scope.budget)
            for key, file in _paths(traces, scope.inputs.values(), "assembly trace").items()
        }
        for key, file in _paths(controls, outputs, "control artifact").items():
            comparison = compare_control(scope.outputs[key], file)
            self.report["controls"][key] = comparison
            if not comparison["same_inventory"]:
                scope.gap("control-inventory-mismatch", key)
        self.replayed = False
        try:
            self._replay(steps)
            self.replayed = True
        except Stop as exc:
            scope.gap(str(exc), "assembly")

    def _inventory(self, output):
        return self.files.get(self.scope.graph.outputs.get(output), {})

    def _check(self, step, source, record, replaced):
        output = self.scope.outputs.get(step["output"])
        if output is None:
            return "missing-output"
        row = self.scope.inputs.get(source["input"])
        require(row and row["build"] == output["build"], "input does not belong to consuming build")
        origin = row["source"]
        record["source"] = origin
        if not origin:
            return row["resolution"]
        if row["status"] != "matched":
            return "unverified-input"
        if self._inventory(origin).get(source["path"]) != identity(source):
            return "source-mismatch"
        if step["operation"] == "exclude":
            return "excluded"
        dest = step["destination"]
        if step["operation"] == "copy" and identity(source) != identity(dest):
            return "copy-mismatch"
        if replaced:
            return "replaced"
        if self._inventory(output["id"]).get(dest["path"]) != identity(dest):
            return "destination-mismatch"
        if "action" in source:
            trace = self.traces.get(source["input"])
            if not trace:
                return "missing-journal"
            gap = trace.check(output, row, source, record)
            if gap:
                return gap
        analysis = self.reports.get(output["id"])
        if analysis:
            gap = analysis.check(step, source, record, self.limits)
            if gap:
                return gap
        elif step["operation"] != "copy":
            return "missing-analysis"
        return "delivered"

    def _replay(self, steps):
        expected = {b["id"] + ":" + o["id"] for b in self.scope.bundles for o in b["outputs"]}
        # Compute all winners first. Even an unverifiable later write masks
        # the old occurrence, including when both payloads happen to match.
        winners = {}
        requested_traces = set()
        replaced_by = {}
        for index, step in enumerate(steps):
            self.limits.check()
            _validate(step, expected)
            for source in step["sources"]:
                self.limits.entry()
                if "action" in source:
                    requested_traces.add(source["input"])
            if "destination" in step:
                key = step["output"], step["destination"]["path"]
                if key in winners:
                    replaced_by[winners[key]] = index
                winners[key] = index

        self.writes = set(winners)
        require(self.traces.keys() <= requested_traces, "input trace requires a recorded action")
        history = self.report["history"]
        survival = {}
        for index, step in enumerate(steps):
            consumer = step["output"]
            for source in step["sources"]:
                self.limits.check()
                entry = {
                    "step": index,
                    "operation": step["operation"],
                    "consumer": consumer,
                    "source": None,
                    "from": source,
                    "to": step.get("destination"),
                    "replaced_by": replaced_by.get(index),
                }
                if "linked_sha256" in step:
                    entry["linked_sha256"] = step["linked_sha256"]
                status = entry["status"] = self._check(step, source, entry, index in replaced_by)
                ref = len(history)
                history.append(entry)
                origin = entry["source"]
                if origin:
                    survival.setdefault((origin, consumer), set())
                if status != "delivered":
                    if status not in ("excluded", "replaced"):
                        self.scope.gap(status, source["input"], source["path"])
                    continue
                if any(m["status"] != "matched" for m in entry.get("members", ())):
                    self.scope.gap("ambiguous-member", source["input"], source["path"])
                survival[origin, consumer].add(source["path"])
                self.links[consumer if self.upstream else origin].append(ref)
        for (origin, consumer), paths in survival.items():
            count = len(self._inventory(origin))
            self.report["survival"].append(
                {
                    "source": origin,
                    "consumer": consumer,
                    "total": count,
                    "delivered": len(paths),
                    "status": "none-confirmed" if not paths else "partial" if len(paths) < count else "all",
                }
            )

    def destinations(self, starts, path):
        selected = []
        for key in starts:
            if (key, path) in self.writes:
                selected.append(key)
            elif path in self._inventory(key):
                self.scope.gap("unmapped-destination", key, path)
        return selected

    def edges(self, key, hops, destination):
        history = self.report["history"]
        start, end = ("to", "from") if self.upstream else ("from", "to")
        path = history[hops[-1]["record"]][end]["path"] if hops else destination or self.source_path
        for ref in self.links.get(key, ()):
            self.limits.check()
            row = history[ref]
            if path is not None and row[start]["path"] != path:
                continue
            if (
                self.member
                and row["operation"] == "link"
                and not any(m["member"] == self.member and m["status"] == "matched" for m in row["members"])
            ):
                continue
            yield (
                row["source"] if self.upstream else row["consumer"],
                {
                    "source": row["source"],
                    "consumer": row["consumer"],
                    "record": ref,
                    "relations": ["assembled"],
                },
            )

    def selected(self, hops):
        return not self.member or any(self.report["history"][h["record"]]["operation"] == "link" for h in hops)

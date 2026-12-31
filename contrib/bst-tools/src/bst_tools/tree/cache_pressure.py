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
"""Correlate sampled CAS changes with explicitly bound scheduler events offline."""

import re
from collections import Counter, defaultdict
from pathlib import Path

from bst_tools.core.json_input import read_json


def _text(value):
    return isinstance(value, str) and value.isprintable() and value.strip() and value not in (".", "..", "-")


def _normalized(element):
    # BuildStream element._get_normal_name and _compose_artifact_name.
    local = element.rsplit(":", 1)[-1].removesuffix(".bst")
    return re.sub("[^a-zA-Z0-9._-]", "_", local.replace("/", "-"))


def _path(base, value):
    if not _text(value):
        raise ValueError("Expected a file path in the pressure manifest")
    return str(base / value)


class Pressure:
    """One explicit, ordered series. Never infer membership from filenames or mtimes."""

    def __init__(self, path, *, pattern="*", top=10):
        self.pattern = pattern
        self.top = top
        data = read_json(path)
        fields = {"format_version", "project", "worker", "observations", "runs", "artifacts"}
        if (
            not isinstance(data, dict)
            or set(data) != fields
            or type(data["format_version"]) is not int
            or data["format_version"] != 1
            or not _text(data["worker"])
            or not _text(data["project"])
            or "/" in data["project"]
            or not isinstance(data["observations"], list)
            or not isinstance(data["artifacts"], dict)
            or not isinstance(data["runs"], list)
            or not data["runs"]
        ):
            raise ValueError("Expected a cache pressure manifest v1")
        self.project = data["project"]
        self.worker = data["worker"]
        self.mapping = data["artifacts"]
        for element, package in self.mapping.items():
            if (
                not _text(element)
                or not element.endswith(".bst")
                or not _text(package)
                or package.count("/") != 1
                or not all(_text(p) for p in package.split("/"))
            ):
                raise ValueError("Expected qualified .bst names mapped to project/normalized-element")
        base = Path(path).parent
        self.paths = [_path(base, p) for p in data["observations"]]
        self.pairs = []
        self.bindings = []
        for run in data["runs"]:
            if (
                not isinstance(run, dict)
                or set(run) != {"from_sequence", "to_sequence", "snapshot", "log"}
                or any(type(run[f]) is not int for f in ("from_sequence", "to_sequence"))
                or run["from_sequence"] < 1
                or run["to_sequence"] != run["from_sequence"] + 1
            ):
                raise ValueError("Bind each pressure run to consecutive observation numbers, snapshot and log")
            self.bindings.append((run["from_sequence"], run["to_sequence"]))
            self.pairs.append((_path(base, run["snapshot"]), _path(base, run["log"])))
        if self.bindings != sorted(self.bindings):
            raise ValueError("Supply pressure runs oldest first")

    def _conflicts(self, names):
        # Even an unmapped sibling in the same project can collide. Only the
        # explicit mapping ever authorizes a match, including across junctions.
        projects = {"": self.project}
        invalid = set()
        mismatched = set()
        owners = defaultdict(set)
        for element, package in self.mapping.items():
            project, local = package.split("/")
            junction = element.rpartition(":")[0]
            if projects.setdefault(junction, project) != project:
                invalid.add(junction)
            if local != _normalized(element):
                mismatched.add(package)
            owners[package].add(element)
        for name in names:
            junction = name.rpartition(":")[0]
            if junction in projects:
                owners[projects[junction] + "/" + _normalized(name)].add(name)
        return {
            package: "mapping_conflict"
            if element.rpartition(":")[0] in invalid or package in mismatched
            else "name_collision"
            for element, package in self.mapping.items()
            if element.rpartition(":")[0] in invalid or package in mismatched or len(owners[package]) != 1
        }

    def attach(self, report, names):
        from bst_tools.cas.turnover import pressure_evidence

        groups = defaultdict(list)
        wanted = defaultdict(set)
        for number, (binding, run) in enumerate(zip(self.bindings, report["runs"], strict=True), 1):
            groups[binding].append(number)
            for job in run["jobs"]:
                if job["element"] in self.mapping and job["evidence"] == "full":
                    wanted[binding].add((self.mapping[job["element"]], job["key"]))
        data = pressure_evidence(self.paths, wanted, pattern=self.pattern, top=self.top)
        if data["worker"] != self.worker:
            raise ValueError("Pressure manifest worker differs from the observations")
        intervals = data["intervals"]
        if set(groups) != {(i["from_sequence"], i["to_sequence"]) for i in intervals if not i["missing"]}:
            raise ValueError("Bind every observed interval to its snapshot and log. Do not bind gaps.")
        conflicts = self._conflicts(names)
        context = report["compatibility"]["status"]
        if any(run["context"]["project"] != self.project for run in report["runs"]):
            context = "conflicting"
        tracker = _Tracker(self.mapping, conflicts, context)
        for pair, before, after in zip(intervals, data["observations"], data["observations"][1:]):
            pair.update(
                before_id=before["id"],
                after_id=after["id"],
                runs=groups.get((before["sequence"], after["sequence"]), []),
            )
            if pair["missing"]:
                tracker.gap()
                continue
            tracker.observe(pair, report["runs"])
        data.update(project=self.project, summary=tracker.totals(), context=context, causation="unknown")
        unresolved = any(
            row["uncertainty"] for pair in intervals for field in ("arrivals", "losses") for row in pair.get(field, ())
        )
        _rank_arrivals(data)
        report["pressure"] = data
        if tracker.counts["uncertain"] or context != "matching" or unresolved:
            report["issues"].append("uncertain_pressure")
        if any(i["missing"] for i in intervals):
            report["issues"].append("pressure_gap")


def _rank_arrivals(data):
    """Keep the original net-growth correlation and a separate new-content cohort."""
    summary = data["summary"]
    rows = {row["element"]: row for row in data["ranking"]["rows"]}
    for row in rows.values():
        row.update(arrivals=[], other_lost_keys=0, other_rebuild_seconds=0)
    fields = ("new_bytes", "new_sole_bytes", "new_shared_bytes")
    summary.update(dict.fromkeys(fields, 0), rebuilds=0, rebuild_seconds=0, new_rebuilds=0, new_rebuild_seconds=0)
    for pair in data["intervals"]:
        if pair["missing"]:
            continue
        for field in fields:
            summary[field] += pair["delta"][field]
        arrivals = pair.pop("arrivals")
        pair["growth"] = [item for item in arrivals if item["added_bytes"] > item["lost_bytes"]]
        growing = {item["package"] for item in pair["growth"]}
        new = {item["package"] for item in arrivals if item["new_bytes"]}
        # Each loss closes at most once. Keep its event ID on the interval
        # rather than duplicating every later job for every concurrent package.
        losses = Counter()
        seconds = Counter()
        for loss in pair["losses"]:
            package = loss["package"]
            losses[package] += 1
            seconds[package] += loss["rebuild_seconds"] or 0
            if loss["rebuild_seconds"] is not None:
                for prefix, candidates in (("", growing), ("new_", new)):
                    if len(candidates) > int(package in candidates):
                        summary[prefix + "rebuilds"] += 1
                        summary[prefix + "rebuild_seconds"] += loss["rebuild_seconds"]
        total = sum(seconds.values())
        for item in arrivals:
            package = item["package"]
            item["other_lost_keys"] = len(pair["losses"]) - losses[package]
            item["other_rebuild_seconds"] = total - seconds[package]
            row = rows.get(package)
            if row is not None:
                row["arrivals"].append({"to_sequence": pair["to_sequence"], **item})
                if item["new_bytes"]:
                    row["other_lost_keys"] += item["other_lost_keys"]
                    row["other_rebuild_seconds"] += item["other_rebuild_seconds"]


class _Tracker:
    def __init__(self, mapping, conflicts, context):
        self.mapping = mapping
        self.owners = {package: element for element, package in mapping.items()}
        self.conflicts = conflicts
        self.context = context
        self.built = defaultdict(set)
        self.pending = {}
        self.unknown = {}
        self.counts = Counter()

    def gap(self):
        self.pending.clear()
        self.unknown.clear()
        self.built.clear()

    def reason(self, package):
        if self.context != "matching":
            return self.context + "_context"
        if package not in self.owners:
            return "missing_mapping"
        return self.conflicts.get(package)

    def jobs(self, pair, runs):
        jobs = []
        writers = Counter()
        for number in pair["runs"]:
            run = runs[number - 1]
            run["pressure_interval"] = pair["to_sequence"]
            for ordinal, job in enumerate(run["jobs"], 1):
                package = self.mapping.get(job["element"])
                token = package, job["key"]
                event = {"id": f"{number}.{ordinal}", "package": package, "to_sequence": pair["to_sequence"]}
                job["pressure"] = event
                writers[job["element"]] += 1
                jobs.append((job, token, event))
        matched = {}
        for job, token, event in jobs:
            package, key = token
            reason = self.reason(package)
            if job["evidence"] != "full":
                reason = "key_" + job["evidence"]
            elif writers[job["element"]] > 1:
                reason = "multiple_successes"
            elif job["state"] == "cached" and job["action"] == "build":
                reason = "cached_before_build"
            elif not reason and token not in pair["observed"]:
                reason = "key_not_observed"
            if reason:
                event.update(kind="uncertain", reason=reason)
                self.counts["uncertain"] += 1
                continue
            if job["action"] == "pull":
                kind = "pull"
            else:
                prior = self.built[package]
                kind = "repeat" if key in prior else "different_key" if prior else "first_build"
                prior.add(key)
            event["kind"] = kind
            self.counts[kind] += 1
            self.counts[kind + "_seconds"] += job["seconds"]
            matched[token] = job
        del pair["observed"]
        return matched

    def observe(self, pair, runs):
        for package in pair.pop("unkeyed"):
            self.unknown[package] = pair["to_sequence"]
        matched = self.jobs(pair, runs)
        # Close a loss on its first observed return, even if a pull, an
        # unverified event or an external writer brought the key back.
        for token in pair.pop("arrived"):
            pending = self.pending.pop(token, None)
            if pending is None:
                continue
            loss, since = pending
            if self.unknown.get(token[0], 0) >= since:
                loss["uncertainty"] = loss["uncertainty"] or "unkeyed_refs"
            job = matched.get(token)
            loss["return_sequence"] = pair["to_sequence"]
            loss["return_kind"] = "unverified"
            if job is None or loss["uncertainty"]:
                continue
            job["pressure"]["after_loss_sequence"] = since
            loss["event"] = job["pressure"]["id"]
            loss["return_kind"] = job["action"]
            if job["action"] == "build":
                loss["rebuild_seconds"] = job["seconds"]
        by_package = defaultdict(list)
        for (package, _), job in matched.items():
            by_package[package].append(job["pressure"]["id"])
        for item in pair["arrivals"]:
            package = item["package"]
            item.update(events=by_package[package], uncertainty=self.reason(package))
        # Store losses once per observation pair. All concurrent growers
        # except the lost package itself are candidates, never proven causes.
        pair["losses"] = []
        for token in pair.pop("lost"):
            package, key = token
            reason = self.reason(package)
            if not reason and self.unknown.get(package) == pair["to_sequence"]:
                reason = "unkeyed_refs"
            loss = {
                "package": package,
                "key": key,
                "element": self.owners.get(package) if not reason else None,
                "uncertainty": reason,
                "rebuild_seconds": None,
            }
            pair["losses"].append(loss)
            self.pending[token] = loss, pair["to_sequence"]

    def totals(self):
        for kind in ("first_build", "different_key", "repeat", "pull", "uncertain"):
            self.counts.setdefault(kind, 0)
            if kind != "uncertain":
                self.counts.setdefault(kind + "_seconds", 0)
        self.counts["builds"] = sum(self.counts[k] for k in ("first_build", "different_key", "repeat"))
        self.counts["build_seconds"] = sum(
            self.counts[k + "_seconds"] for k in ("first_build", "different_key", "repeat")
        )
        return dict(self.counts)


def _ranking_lines(data, run_number):
    ranking = data["ranking"]
    summary = data["summary"]
    yield (
        f"New file content · {summary['new_bytes']} B global ({summary['new_sole_bytes']} sole, "
        f"{summary['new_shared_bytes']} shared) · {ranking['known_intervals']}/{len(data['intervals'])} known intervals"
    )
    yield (
        f"Later builds after loss alongside new content · jobs {summary['new_rebuilds']} · "
        f"{summary['new_rebuild_seconds']:g}s counted once"
    )
    yield f"Ranked by new bytes · {len(ranking['rows'])} of {ranking['matched']} matches · package totals can overlap"
    pairs = {pair["to_sequence"]: pair for pair in data["intervals"]}
    for row in ranking["rows"]:
        yield (
            f"  {row['element']} · present {row['present']}/{len(data['observations'])} · keys {row['distinct_keys']} "
            f"· lost {row['lost_keys']} · new {row['new_bytes']} B ({row['new_sole_bytes']} sole, "
            f"{row['new_shared_bytes']} shared) · already present {row['already_present_bytes']} B "
            f"· other keys lost {row['other_lost_keys']} · later builds {row['other_rebuild_seconds']:g}s"
        )
        for item in row["arrivals"]:
            pair = pairs[item["to_sequence"]]
            if run_number is not None and run_number not in pair["runs"]:
                continue
            evidence = ", ".join(item["events"]) or item["uncertainty"] or "no matching job"
            yield (
                f"    #{pair['from_sequence']} → #{pair['to_sequence']} · +{item['added_bytes']} -{item['lost_bytes']} B "
                f"· new {item['new_bytes']} B · jobs {evidence}"
            )
    yield "Check independent worker and quota logs for writes, cache hits, disk use and evictions."


def pressure_lines(report, *, run_number=None, selected=None):
    """Render the same evidence in the audit and the selected offline review run."""
    data = report["pressure"]
    s = data["summary"]
    yield f"CAS pressure · {data['worker']} · sampled presence · cache hits and eviction cause unknown"
    yield (
        f"Confirmed builds {s['builds']} ({s['build_seconds']:g}s) · first {s['first_build']} · "
        f"different key {s['different_key']} ({s['different_key_seconds']:g}s) · "
        f"same key {s['repeat']} ({s['repeat_seconds']:g}s) · pulls {s['pull']} ({s['pull_seconds']:g}s) · "
        f"uncertain {s['uncertain']}"
    )
    yield f"Later builds after loss alongside growth · jobs {s['rebuilds']} · {s['rebuild_seconds']:g}s counted once"
    yield from _ranking_lines(data, run_number)
    for pair in data["intervals"]:
        if pair["missing"]:
            yield f"  #{pair['from_sequence']} → #{pair['to_sequence']} · gap, changes unknown"
            continue
        if run_number is not None and run_number not in pair["runs"]:
            continue
        yield (
            f"  #{pair['from_sequence']} → #{pair['to_sequence']} · {pair['before_id'][:12]} → {pair['after_id'][:12]}"
        )
        for i in pair["runs"]:
            for job in report["runs"][i - 1]["jobs"]:
                if selected is not None and job is not selected:
                    continue
                event = job["pressure"]
                label = event.get("reason", event["kind"]).replace("_", " ")
                if "after_loss_sequence" in event:
                    label += f" after loss at #{event['after_loss_sequence']}"
                yield (
                    f"    Job {event['id']}  {job['element']}  {job['action']} {job['seconds']:g}s  "
                    f"{label}  {job['logged_key'] or '?'}"
                )
        for item in pair["growth"]:
            net = item["added_bytes"] - item["lost_bytes"]
            evidence = (
                "jobs " + ", ".join(item["events"]) if item["events"] else item["uncertainty"] or "no matching job"
            )
            yield (
                f"    Growth {item['package']} +{net} B · {evidence} · other keys lost {item['other_lost_keys']} · "
                f"{item['other_rebuild_seconds']:g}s later builds"
            )
        for loss in pair["losses"]:
            detail = loss["uncertainty"] or "no confirmed return"
            if "return_sequence" in loss:
                detail = f"#{loss['return_sequence']} {loss['return_kind']}"
                if loss["uncertainty"]:
                    detail += " " + loss["uncertainty"]
                if "event" in loss:
                    detail += f" job {loss['event']}"
                if loss["rebuild_seconds"] is not None:
                    detail += f" {loss['rebuild_seconds']:g}s"
            yield f"    Lost {loss['package']} {loss['key']} · {detail}"

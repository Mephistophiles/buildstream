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
"""Offline plan and cache comparisons shared by review consumers."""

from dataclasses import dataclass
from pathlib import Path

from .build_log import compare_log, read_log
from .cache_analysis import audit
from .explain import analyze_pair
from .model import read_snapshot, snapshot_window
from .plan import plan_with_adjacency
from .semantic import SemanticDiff
from .traversal import walk


class ReviewSeries:
    """Retain the audit, loading only the comparison selected in the UI."""

    def __init__(self, pairs, days, deps, *, pressure=None):
        if any("-" in pair for pair in pairs):
            raise ValueError("Interactive review needs snapshot and log files, not stdin")
        paths, _ = snapshot_window([p for p, _ in pairs], days)
        self.files = {str(p): self.stamp(p) for pair in pairs[-len(paths) :] for p in pair}
        if pressure is not None:
            self.files.update({p: self.stamp(p) for p in pressure.paths})
        self.report = audit(pairs, days=days, deps=deps, limit=None, pressure=pressure)
        self.runs = self.report["runs"]
        self.check(self.files)
        self.totals = {(r["element"], r["key"]): r for r in self.report["ranking"]}
        self.jobs = [(i, j) for i, run in enumerate(self.runs, 1) for j in run["jobs"]]
        self.jobs.sort(key=lambda pair: ("repeat" not in pair[1], -pair[1]["seconds"], pair[1]["element"], pair[0]))
        self.selection = ("all" if self.jobs and pressure is None else "runs", "", 0, False)

    @staticmethod
    def stamp(path):
        info = Path(path).stat()
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns

    def check(self, paths):
        for path in paths:
            if self.stamp(path) != self.files[path]:
                raise ValueError(f"File changed since audit. Restart bst-review to reload {path}")

    def load(self, before, after):
        # Run numbers are one-based, as in bst-cache-audit JSON.
        first, last = self.runs[before - 1], self.runs[after - 1]
        paths = first["snapshot"], last["snapshot"], last["log"]
        self.check((*paths, first["log"]))
        old = read_snapshot(paths[0])
        new = read_snapshot(paths[1]) if paths[1] != paths[0] else old
        log = read_log(paths[2])
        # Preserve collisions found outside the two snapshots selected for review.
        log["ambiguous"] = {
            (job["element"], job["logged_key"]) for job in last["jobs"] if job["evidence"] == "ambiguous"
        }
        self.check((*paths, first["log"]))
        labels = (f"#{before} {Path(paths[0]).name}", f"#{after} {Path(paths[1]).name}")
        return old, new, log, labels


def compare_plans(graphs, targets, options, log):
    reports = []
    for graph in graphs:
        roots = [n for n in (targets or graph.targets) if n in graph.nodes]
        if not roots or (graph.cache_state is None and not options.get("cold")):
            reports.append(None)
        else:
            reports.append(plan_with_adjacency(graph, roots, comparison_graphs=graphs, **options))
    actual = compare_log(reports[1], log) if log and reports[1] else None
    return reports, actual


def covering_root(adjacencies, roots, name):
    """Prefer a current root. Walk each revision at most once."""
    for adjacency, targets in reversed(list(zip(adjacencies, roots))):
        parents = walk(adjacency, targets, destination=name)
        state = (name, "all")
        if state in parents:
            while parents[state] is not None:
                state = parents[state]
            return state[0]
    return None


def plan_rows(reports, actual):
    """List discrepancies first, then changed jobs, then unchanged jobs."""
    before, after = [report["elements"] if report else {} for report in reports]
    observed = actual["elements"] if actual else {}
    names = before.keys() | after.keys() | observed.keys()
    discrepancies = {name for name, row in observed.items() if row["outcome"] != "matched" or row["issues"]}
    changed = {name for name in names if before.get(name) != after.get(name)}
    return sorted(names, key=lambda n: (n not in discrepancies, n not in changed, n)), changed | discrepancies


@dataclass
class Comparison:
    model: SemanticDiff
    report: dict
    log: dict
    labels: tuple[str, str]
    roots: list[str]
    target: str
    name: str | None
    section: str


def comparison(series, before, after, targets, name, section, grouped):
    old, new, log, labels = series.load(before, after)
    roots = list(dict.fromkeys(targets or sorted(set(old.targets) | set(new.targets))))
    roots = [r for r in roots if r in old.nodes or r in new.nodes]
    if not roots:
        raise ValueError("No selected target in these snapshots.")
    common = [n for n in roots if n in old.nodes and n in new.nodes]
    model = SemanticDiff(old, new, common, with_consumers=True)
    target = next((r for r in roots if r in new.targets), roots[0])
    if name:
        target = covering_root(model.adjacency, [targets or g.targets for g in model.graphs], name)
        if target is None:
            raise ValueError("No path from a selected root in either snapshot.")
    report = analyze_pair(old, new, model=model, limit=100, grouped=grouped)
    return Comparison(model, report, log, labels, roots, target, name, section)


def unverified(job):
    return job["evidence"] not in ("full", "prefix")


def cache_rows(series, mode, term):
    runs = series.runs
    term = term.casefold()
    if mode == "runs":
        return [(i, None) for i, run in enumerate(runs, 1) if term in run["snapshot"].casefold()]

    def selected(job):
        return (
            mode == "all"
            or (mode == "repeats" and "repeat" in job)
            or (mode == "pulls" and job["action"] == "pull")
            or (mode == "unverified" and (unverified(job) or job.get("pressure", {}).get("kind") == "uncertain"))
        )

    return [
        (i, job)
        for i, job in series.jobs
        if selected(job)
        and (
            not term
            or term in job["element"].casefold()
            or term in (job["key"] or "")
            or term in job["logged_key"].casefold()
            or term in runs[i - 1]["snapshot"].casefold()
        )
    ]

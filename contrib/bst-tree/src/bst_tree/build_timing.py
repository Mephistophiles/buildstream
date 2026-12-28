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
"""Offline build timing from successful scheduler jobs and pre-build snapshots."""

import heapq
from collections import defaultdict
from graphlib import TopologicalSorter

from .build_log import paired_runs
from .model import snapshot_window
from .plan import plan, requirements

_US = 1_000_000
_DAY = 86400 * _US


def critical_path(tasks, durations, *, savings=False):
    """Longest artifact/runtime path and exact single-job savings under unlimited parallelism."""
    order = list(TopologicalSorter(tasks).static_order())
    weight = {t: round(durations.get(t[0], 0) * _US) if t[1] == "artifact" else 0 for t in order}
    finish = {None: 0}
    parent = {}
    for task in order:
        parent[task] = max(tasks[task], key=finish.get, default=None)
        finish[task] = finish[parent[task]] + weight[task]
    last = max(finish, key=finish.get)
    longest = finish[last]
    path = []
    while last is not None:
        if last[1] == "artifact" and last[0] in durations:
            path.append(last[0])
        last = parent[last]
    result = {"seconds": longest / _US, "path": path[::-1]}
    if not savings:
        return result

    # Every path bypassing a vertex either stays to one side of it in
    # topological order, or uses an edge crossing that position. Sweep
    # those edges once instead of replaying the DAG for every candidate.
    position = {task: i for i, task in enumerate(order)}
    successors = defaultdict(list)
    for task, inputs in tasks.items():
        for dep in inputs:
            successors[dep].append(task)
    tail = {}
    right = [0] * (len(order) + 1)
    for task in reversed(order):
        i = position[task]
        tail[task] = weight[task] + max((tail[t] for t in successors[task]), default=0)
        right[i] = max(right[i + 1], tail[task])
    crossing = []
    left = 0
    ranking = []
    for i, task in enumerate(order):
        while crossing and crossing[0][1] <= i:
            heapq.heappop(crossing)
        bypass = max(left, right[i + 1], -crossing[0][0] if crossing else 0)
        gain = min(weight[task], longest - bypass)
        if gain > 0:
            ranking.append({"element": task[0], "seconds": weight[task] / _US, "potential_seconds": gain / _US})
        left = max(left, finish[task])
        for child in successors[task]:
            if position[child] > i + 1:
                heapq.heappush(crossing, (-(finish[task] + tail[child]), position[child]))
    result["ranking"] = sorted(ranking, key=lambda x: (-x["potential_seconds"], x["element"]))
    return result


def _intervals(log, successful):
    start, end = log["start_us"], log["end_us"]
    if start is None or end is None:
        raise ValueError("No wallclock-us session boundaries")
    elapsed = (end - start) % _DAY
    if log["elapsed_seconds"] >= 86400 or abs(elapsed / _US - log["elapsed_seconds"]) > 1:
        raise ValueError("Ambiguous wall clock or session duration")
    intervals = {}
    for name, event in successful.items():
        starts = [e for e in log["jobs"][name] if e["status"] == "START" and e["action"] == event["action"]]
        if len(starts) != 1 or "wallclock_us" not in starts[0] or "wallclock_us" not in event:
            raise ValueError(f"Missing or ambiguous job timestamps: {name}")
        a, b = ((e["wallclock_us"] - start) % _DAY for e in (starts[0], event))
        if not a <= b <= elapsed:
            raise ValueError(f"Job outside session: {name}")
        intervals[name] = (a, b)
    return elapsed, intervals


def timeline(log, successful, tasks, jobs):
    """Non-overlapping wall intervals plus per-job waits. Job waits are not additive."""
    elapsed, intervals = _intervals(log, successful)
    changes = defaultdict(lambda: [0, 0])
    changes.update({0: [0, 0], elapsed: [0, 0]})
    for name, (a, b) in intervals.items():
        kind = 0 if successful[name]["action"] == "build" else 1
        changes[a][kind] += 1
        changes[b][kind] -= 1
    # Store a prefix integral at every possible ready/start instant.
    full = {}
    busy = [0, 0, 0, 0]
    builds = pulls = peak = previous = saturated = builder_time = 0
    for at, (db, dp) in sorted(changes.items()):
        span = at - previous
        busy[bool(builds) + 2 * bool(pulls)] += span
        builder_time += builds * span
        if jobs and builds >= jobs:
            saturated += span
        full[at] = saturated
        builds += db
        pulls += dp
        peak = max(peak, builds)
        previous = at
    if jobs and peak > jobs:
        raise ValueError(f"Observed {peak} simultaneous builds exceed --jobs {jobs}")
    finished = {}
    rows = {}
    for task in TopologicalSorter(tasks).static_order():
        ready = max((finished[t] for t in tasks[task]), default=0)
        finished[task] = ready
        name, phase = task
        if phase != "artifact" or name not in successful:
            continue
        a, b = intervals[name]
        if a < ready:
            raise ValueError(f"Job started before its dependencies finished: {name}")
        finished[task] = b
        build = successful[name]["action"] == "build"
        blocked = full[a] - full[ready] if build and jobs else None
        rows[name] = {
            "action": successful[name]["action"],
            "start_seconds": a / _US,
            "end_seconds": b / _US,
            "dependency_ready_seconds": ready / _US,
            "ready_wait_seconds": (a - ready) / _US,
            "at_capacity_seconds": None if blocked is None else blocked / _US,
            "unknown_wait_seconds": (a - ready - (blocked or 0)) / _US,
        }
    return {
        "elapsed_seconds": elapsed / _US,
        "peak_builders": peak,
        "builder_seconds": builder_time / _US,
        "unused_slot_seconds": (jobs * elapsed - builder_time) / _US if jobs else None,
        "at_capacity_seconds": saturated / _US if jobs else None,
        "unknown_seconds": busy[0] / _US,
        "build_only_seconds": busy[1] / _US,
        "pull_only_seconds": busy[2] / _US,
        "overlap_seconds": busy[3] / _US,
        "elements": rows,
    }


def _analyze(graph, log, targets, deps, cold, retry_failed, history, jobs):
    prediction = plan(graph, targets, deps=deps, cold=cold, retry_failed=retry_failed, history=history)
    estimate = prediction["estimate"]
    predicted = None
    if estimate["critical_path_seconds"] is not None:
        _, tasks = requirements(graph, targets, deps, cold, retry_failed)
        durations = {name: row["median_seconds"] for name, row in estimate["elements"].items()}
        predicted = critical_path(tasks, durations)

    successes = {}
    issues = []
    if log["session"] != "success":
        issues.append("Incomplete or failed session")
    for name, events in log["jobs"].items():
        completed = [e for e in events if e["status"] == "SUCCESS"]
        if len(completed) > 1:
            issues.append(f"Multiple successful jobs: {name}")
        elif completed:
            event = completed[0]
            key = graph.nodes.get(name, {}).get("key")
            brief = event["key"]
            if key and brief and not key.startswith(brief):
                issues.append(f"Key mismatch: {name}")
            successes[name] = event

    pulled = {n for n, event in successes.items() if event["action"] == "pull"}
    rows, tasks = requirements(graph, targets, deps, cold, retry_failed, pulled=pulled)
    expected = {name for name, row in rows.items() if row["action"] in ("build", "pull")}
    for name in sorted(expected - successes.keys()):
        issues.append(f"Missing successful job: {name}")
    for name in sorted(successes.keys() - expected):
        issues.append(f"Unexpected job: {name}")
    for name, row in rows.items():
        if row["action"] in ("unknown", "blocked"):
            issues.append(f"Unresolved requirement: {name}")
    report = {
        "session": log["session"],
        "targets": targets,
        "elapsed_seconds": log["elapsed_seconds"],
        "predicted": predicted,
        "missing_history": estimate["missing"],
        "observed": None,
        "prediction_error_seconds": None,
        "builds": len(successes) - len(pulled),
        "pulls": len(pulled),
        "pull_job_seconds": sum(successes[n]["seconds"] for n in sorted(pulled)),
        "issues": issues,
        "timeline": None,
        "timeline_unavailable": None,
        "rerun": None,
    }
    if issues:
        report["timeline_unavailable"] = "Incomplete job evidence"
        return report, None

    durations = {name: event["seconds"] for name, event in successes.items()}
    observed = critical_path(tasks, durations, savings=True)
    observed["resolution_seconds"] = max((e["resolution_seconds"] for e in successes.values()), default=0)
    for row in observed["ranking"]:
        row["action"] = successes[row["element"]]["action"]
    report["observed"] = observed
    if predicted is not None:
        report["prediction_error_seconds"] = round(observed["seconds"] - predicted["seconds"], 6)
    try:
        report["timeline"] = timeline(log, successes, tasks, jobs)
    except ValueError as exc:
        report["timeline_unavailable"] = str(exc)
    return report, (tasks, successes)


def _rerun(previous, current, previous_data, data):
    if not previous_data or not data or previous["targets"] != current["targets"]:
        return None
    old_tasks, old = previous_data
    tasks, jobs = data
    if tasks != old_tasks or jobs.keys() != old.keys() or any(jobs[n]["action"] != old[n]["action"] for n in jobs):
        return None
    checks = []
    for row in previous["observed"]["ranking"]:
        name = row["element"]
        saved = round(old[name]["seconds"] - jobs[name]["seconds"], 6)
        checks.append(
            {
                "element": name,
                "action": row["action"],
                "job_seconds_saved": saved,
                "prior_potential_seconds": row["potential_seconds"],
                "isolated_path_seconds_saved": min(saved, row["potential_seconds"]),
            }
        )
    return {
        "previous_run": previous["run"],
        "critical_path_seconds_saved": round(previous["observed"]["seconds"] - current["observed"]["seconds"], 6),
        "elapsed_seconds_saved": round(previous["elapsed_seconds"] - current["elapsed_seconds"], 6),
        "recommendations": checks,
    }


def analyze_runs(pairs, *, targets=(), deps="run", cold=False, retry_failed=False, jobs=None, history=None):
    """Forecast each run before contributing its successful local jobs to later forecasts."""
    if not pairs:
        raise ValueError("Supply at least one snapshot and log pair")
    pairs = [(str(snapshot), str(log)) for snapshot, log in pairs]
    snapshot_window([p for p, _ in pairs], None)
    if jobs is not None and jobs < 1:
        raise ValueError("--jobs must be positive")
    samples = list(history or ())
    runs = []
    prior = None
    for snapshot, path, graph, log in paired_runs(pairs):
        roots = sorted(set(targets or graph.targets))
        try:
            row, data = _analyze(graph, log, roots, deps, cold, retry_failed, samples, jobs)
        except ValueError as exc:
            raise ValueError(f"{snapshot} / {path}: {exc}") from exc
        row.update(run=len(runs) + 1, snapshot=snapshot, log=path)
        if runs:
            row["rerun"] = _rerun(runs[-1], row, prior, data)
        if data:
            context = samples[0].get("context") if samples else None
            for event in data[1].values():
                if event["action"] == "build":
                    samples.append(dict(event, context=context) if context else event)
        runs.append(row)
        prior = data
    return {
        "format_version": 1,
        "query": "build-timing",
        "deps": deps,
        "cold": cold,
        "retry_failed": retry_failed,
        "jobs": jobs,
        "complete": all(run["observed"] is not None for run in runs),
        "runs": runs,
    }


def render_timing(report):
    lines = []
    for run in report["runs"]:
        lines.append(
            f"Run #{run['run']} · {run['log']} · {run['session']} · {run['builds']} builds, {run['pulls']} pulls"
        )
        if run["elapsed_seconds"] is not None:
            lines.append(f"  Session {run['elapsed_seconds']}s · successful pull work {run['pull_job_seconds']}s")
        if run["predicted"]:
            lines.append(
                f"  Predicted critical path {run['predicted']['seconds']}s · " + " -> ".join(run["predicted"]["path"])
            )
        else:
            lines.append(
                f"  Prediction unavailable · {len(run['missing_history'])} missing timings or incomplete plan"
            )
        observed = run["observed"]
        if observed is None:
            lines.extend(f"  Incomplete: {issue}" for issue in run["issues"])
            continue
        if observed["resolution_seconds"] == 1:
            lines.append("  Whole-second log: job durations are truncated. Use elapsed-us for precise timing.")
        lines.append(f"  Observed job critical path {observed['seconds']}s · " + " -> ".join(observed["path"]))
        if run["prediction_error_seconds"] is not None:
            lines.append(f"  Observed minus predicted {run['prediction_error_seconds']:+}s")
        timeline_info = run["timeline"]
        if timeline_info is None:
            lines.append("  Wall intervals unknown: " + run["timeline_unavailable"])
        else:
            lines.append(
                f"  Build only {timeline_info['build_only_seconds']}s · pull only {timeline_info['pull_only_seconds']}s"
                f" · overlap {timeline_info['overlap_seconds']}s · unknown {timeline_info['unknown_seconds']}s"
            )
            if timeline_info["at_capacity_seconds"] is not None:
                lines.append(
                    f"  Peak builders {timeline_info['peak_builders']}/{report['jobs']}"
                    f" · full capacity {timeline_info['at_capacity_seconds']}s"
                    f" · unused builder slots {timeline_info['unused_slot_seconds']} slot-seconds"
                )
            waits = [i for i in timeline_info["elements"].items() if i[1]["action"] == "build"]
            for name, job in sorted(waits, key=lambda x: -x[1]["ready_wait_seconds"])[:10]:
                busy = job["at_capacity_seconds"]
                capacity = "unknown" if busy is None else f"{busy}s"
                lines.append(
                    f"    {name} · dependencies ready at {job['dependency_ready_seconds']}s"
                    f" · ready wait {job['ready_wait_seconds']}s · at capacity {capacity}"
                    f" · unexplained {job['unknown_wait_seconds']}s"
                )
        if observed["ranking"]:
            lines.append("  Single-job critical path savings · upper bounds, not additive")
            for row in observed["ranking"][:10]:
                lines.append(f"    {row['potential_seconds']}s · {row['action']} {row['element']}")
        rerun = run["rerun"]
        if rerun:
            lines.append(
                f"  Saved vs #{rerun['previous_run']} · critical path {rerun['critical_path_seconds_saved']:+}s"
                f" · session {rerun['elapsed_seconds_saved']:+}s"
            )
            for entry in rerun["recommendations"][:10]:
                lines.append(
                    f"    {entry['element']} · job {entry['job_seconds_saved']:+}s"
                    f" · isolated path effect {entry['isolated_path_seconds_saved']:+}s"
                )
    return "\n".join(lines)

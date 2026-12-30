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

from .build_history import check_history, estimate
from .build_log import ISSUES, collect_keys, job_evidence, job_record, paired_runs, successful_jobs
from .context import ContextSeries, build_context, require_context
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


def _analyze(graph, log, targets, deps, cold, retry_failed, jobs):
    prediction = plan(graph, targets, deps=deps, cold=cold, retry_failed=retry_failed)
    rows, tasks = requirements(graph, targets, deps, cold, retry_failed)
    forecast = prediction["build"], tasks if prediction["complete"] else None
    by_name = {}
    completed = []
    issues = []
    if log["session"] != "success":
        issues.append("Incomplete or failed session")
    for name, events in log["jobs"].items():
        jobs_for_name = [event for event, _ in successful_jobs(events)]
        if not jobs_for_name:
            continue
        completed.extend(job_record(event, graph.nodes) for event in jobs_for_name)
        by_name[name] = jobs_for_name
        if len(jobs_for_name) > 1:
            issues.append(f"{ISSUES['multiple']}: {name}")

    pulled = {n for n, events in by_name.items() if len(events) == 1 and events[0]["action"] == "pull"}
    if pulled:
        rows, tasks = requirements(graph, targets, deps, cold, retry_failed, pulled=pulled)
    expected = {name for name, row in rows.items() if row["action"] in ("build", "pull")}
    for name in sorted(expected - by_name.keys()):
        issues.append(f"Missing successful job: {name}")
    for name in sorted(by_name.keys() - expected):
        issues.append(f"Unexpected job: {name}")
    for name, row in rows.items():
        if row["action"] in ("unknown", "blocked"):
            issues.append(f"Unresolved requirement: {name}")
    pulls = [e for e in completed if e["action"] == "pull"]
    report = {
        "session": log["session"],
        "targets": targets,
        "elapsed_seconds": log["elapsed_seconds"],
        "jobs": completed,
        "predicted": None,
        "missing_history": [],
        "observed": None,
        "prediction_error_seconds": None,
        "builds": len(completed) - len(pulls),
        "pulls": len(pulls),
        "pull_job_seconds": sum(e["seconds"] for e in pulls),
        "issues": issues,
        "timeline": None,
        "timeline_unavailable": None,
        "rerun": None,
    }
    if issues:
        report["timeline_unavailable"] = "Incomplete job evidence"
        return report, None, forecast

    successes = {name: events[0] for name, events in by_name.items()}
    durations = {name: event["seconds"] for name, event in successes.items()}
    observed = critical_path(tasks, durations, savings=True)
    observed["resolution_seconds"] = max((e["resolution_seconds"] for e in successes.values()), default=0)
    for row in observed["ranking"]:
        row["action"] = successes[row["element"]]["action"]
    report["observed"] = observed
    try:
        report["timeline"] = timeline(log, successes, tasks, jobs)
    except ValueError as exc:
        report["timeline_unavailable"] = str(exc)
    return report, (tasks, successes), forecast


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


def _forecast(runs, forecasts, samples, keys):
    """Resolve late collisions before training. Only earlier valid builds supply durations."""
    previous_valid = False
    for row, (builds, tasks) in zip(runs, forecasts):
        drift = row["compatibility"]["status"] == "conflicting"
        if drift:
            samples.clear()
        timing = estimate(builds, samples)
        row["missing_history"] = timing["missing"]
        if tasks is not None and not drift and not timing["missing"]:
            durations = {name: item["median_seconds"] for name, item in timing["elements"].items()}
            row["predicted"] = critical_path(tasks, durations)

        conflicts = set()
        for job in row["jobs"]:
            name = job["element"]
            evidence = job["evidence"] = job_evidence(job["key"], job["logged_key"], keys.get(name, ()), legacy=True)
            if evidence in ISSUES:
                conflicts.add(f"{ISSUES[evidence]}: {name}")
        row["issues"].extend(sorted(conflicts))
        if row["issues"]:
            row["observed"] = row["timeline"] = row["rerun"] = None
            row["timeline_unavailable"] = "Incomplete job evidence"
        else:
            if not previous_valid:
                row["rerun"] = None
            if row["predicted"] is not None:
                row["prediction_error_seconds"] = round(row["observed"]["seconds"] - row["predicted"]["seconds"], 6)
            samples.extend(job for job in row["jobs"] if job["action"] == "build")
        previous_valid = not row["issues"]


def analyze_runs(pairs, *, targets=(), deps="run", cold=False, retry_failed=False, jobs=None, history=None):
    """Forecast each run before contributing its successful local jobs to later forecasts."""
    if not pairs:
        raise ValueError("Supply at least one snapshot and log pair")
    pairs = [(str(snapshot), str(log)) for snapshot, log in pairs]
    snapshot_window([p for p, _ in pairs], None)
    if jobs is not None and jobs < 1:
        raise ValueError("--jobs must be positive")
    seed = list(history or ())
    series = check_history(seed)
    pool = series
    scope = seed[0].get("context") if seed else None
    # Track evidence for the entire pool separately. A log from a later
    # snapshot must never inherit the seed's context, even for v1 seeds.
    samples = [{k: v for k, v in row.items() if k != "context"} for row in seed] if scope else seed
    runs = []
    keys = defaultdict(set)
    forecasts = []
    prior = None
    for snapshot, path, graph, log in paired_runs(pairs, series):
        roots = sorted(set(targets or graph.targets))
        try:
            if scope:
                require_context(scope, graph.metadata, allow_drift=True)
            # The series records all evidence. After a conflict the forecast
            # uses only runs since the boundary.
            if pool is not series:
                pool.add(graph.metadata)
            decision = pool.decision()
            drift = decision["status"] == "conflicting"
            if drift:
                pool = ContextSeries()
                pool.add(graph.metadata)
            row, data, forecast = _analyze(graph, log, roots, deps, cold, retry_failed, jobs)
        except ValueError as exc:
            raise ValueError(f"{snapshot} / {path}: {exc}") from exc
        row.update(run=len(runs) + 1, snapshot=snapshot, log=path)
        row.update(context=build_context(graph.metadata), compatibility=decision)
        if runs and not drift:
            row["rerun"] = _rerun(runs[-1], row, prior, data)
        collect_keys(keys, graph.nodes, row["jobs"])
        # Keep only the forecast DAG, sharing it across identical consecutive plans.
        forecasts.append(forecasts[-1] if forecasts and forecasts[-1] == forecast else forecast)
        runs.append(row)
        prior = data
    _forecast(runs, forecasts, samples, {name: sorted(values) for name, values in keys.items()})
    return {
        "format_version": 1,
        "query": "build-timing",
        "compatibility": series.decision(),
        "deps": deps,
        "cold": cold,
        "retry_failed": retry_failed,
        "jobs": jobs,
        "complete": all(run["observed"] is not None for run in runs),
        "runs": runs,
    }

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
"""Analyze saved pre-build snapshots and logs across a series of runs."""

import re
from bisect import bisect_left
from collections import Counter, defaultdict

from .build_log import compare_log, paired_runs
from .context import ContextSeries, build_context, key_evidence
from .explain import build_inputs
from .json_values import same_value
from .model import DETAIL_FIELDS, snapshot_window
from .plan import plan


def _full(key):
    return bool(key and re.fullmatch("[0-9a-f]{64}", key))


def _identity(job, keys):
    """Treat short log keys as supporting evidence only, even when unique in this series."""
    key, logged = job["key"], job["logged_key"]
    evidence = key_evidence(key, logged)
    if evidence != "prefix":
        return evidence
    matches = keys[job["element"]]
    next_index = bisect_left(matches, logged) + 1
    if next_index < len(matches) and matches[next_index].startswith(logged):
        return "ambiguous"
    return "prefix"


def _transition(previous, current, name):
    if name not in current.nodes:
        return "absent"
    if previous is None or name not in previous.nodes:
        return "first_seen"
    old, new = previous.nodes[name]["key"], current.nodes[name]["key"]
    if not _full(old) or not _full(new):
        return "unresolved"
    return "changed" if old != new else "unchanged"


def _explanation(previous, current, name):
    transition = _transition(previous, current, name)
    result = {
        "transition": transition,
        "key": current.nodes.get(name, {}).get("key"),
        "state": (current.cache_state or {}).get(name),
    }
    if transition != "changed":
        return result
    # Inspect only the requested element. Avoid computing all-pairs input closures.
    old, new = previous.adjacency(), current.adjacency()
    before, after = build_inputs(old, name), build_inputs(new, name)
    local = [
        f
        for f in ("kind", "source_info", "workspace")
        if not same_value(previous.nodes[name][f], current.nodes[name][f])
    ]
    if old[name] != new[name]:
        local.append("dependencies")
    detailed = previous.details is not None and current.details is not None
    if detailed:
        local.extend(f for f in DETAIL_FIELDS if not same_value(previous.details[name][f], current.details[name][f]))
    result.update(
        local=local,
        details_compared=detailed,
        added_inputs=sorted(after - before),
        removed_inputs=sorted(before - after),
        changed_inputs=sorted(c for c in before & after if _transition(previous, current, c) == "changed"),
    )
    return result


def _observe(graph, previous, log, deps, explain):
    counts = Counter()
    prediction = plan(graph, deps=deps) if graph.cache_state is not None else None
    result = {
        "session": log["session"],
        "elapsed_seconds": log["elapsed_seconds"],
        "targets": graph.targets,
        "jobs": [],
        "counts": counts,
        "has_cache_state": prediction is not None,
    }
    actual = compare_log(prediction or {"build": [], "elements": {}, "complete": False}, log)
    if prediction is not None:
        for field in ("cached", "build", "blocked", "unknown"):
            counts["planned_" + field] = len(prediction[field])
    for field in ("failed", "skipped", "unobserved"):
        counts[field] = len(actual[field])
    if explain:
        detail = _explanation(previous, graph, explain)
        if prediction is not None:
            detail["prediction"] = prediction["elements"].get(explain, {}).get("action")
        detail["outcome"] = actual["elements"].get(explain, {}).get("outcome") if prediction else None
        detail["events"] = log["jobs"].get(explain, [])
        result["explanation"] = detail
    for name, events in sorted(log["jobs"].items()):
        pull_status = None
        for event in events:
            action, status = event["action"], event["status"]
            if action == "pull":
                pull_status = status
            if status != "SUCCESS":
                continue
            result["jobs"].append(
                {
                    "element": name,
                    "action": action,
                    "key": graph.nodes.get(name, {}).get("key"),
                    "logged_key": event["key"],
                    "seconds": event["seconds"],
                    "resolution_seconds": event["resolution_seconds"],
                    "state": (graph.cache_state or {}).get(name),
                    "previous_state": (previous.cache_state or {}).get(name) if previous is not None else None,
                    "prediction": prediction["elements"].get(name, {}).get("action")
                    if prediction is not None
                    else None,
                    "transition": _transition(previous, graph, name),
                    "prior_pull_status": pull_status if action == "build" else None,
                }
            )
    return result


def _collect(pairs, deps, explain):
    runs = []
    keys = defaultdict(set)
    previous = None
    series = ContextSeries()
    for snapshot, path, graph, log in paired_runs(pairs, series, level="details" if explain else "graph"):
        try:
            run = _observe(graph, previous, log, deps, explain)
        except (ValueError, OSError) as exc:
            raise ValueError(f"{snapshot} / {path}: {exc}") from exc
        run.update(snapshot=snapshot, log=path, context=build_context(graph.metadata), compatibility=series.decision())
        runs.append(run)
        for name, node in graph.nodes.items():
            if _full(node["key"]):
                keys[name].add(node["key"])
        for job in run["jobs"]:
            if _full(job["logged_key"]):
                keys[job["element"]].add(job["logged_key"])
        previous = graph
    if explain and all(
        run["explanation"]["transition"] == "absent" and not run["explanation"]["events"] for run in runs
    ):
        raise ValueError(f"Unknown element: {explain}")
    return runs, {name: sorted(values) for name, values in keys.items()}


def _record_build(job, index, built, pulled, repeats, counts):
    token = job["element"], job["key"]
    exact_key = job["evidence"] == "full"
    if job["state"] == "cached":
        counts["built_despite_cached"] += 1
    if job["previous_state"] == "cached" and job["transition"] == "unchanged" and job["prediction"] == "build":
        counts["no_longer_cached"] += 1
    if token in pulled:
        job["last_pull_run"] = pulled[token]
    if token not in built:
        built[token] = index, index if exact_key else None
        if token in pulled:
            counts["built_after_pull"] += 1
        return

    # A full match requires two full log keys. A prefix-supported first
    # observation must not weaken later full matches or inflate their cost.
    first, full = built[token]
    exact = full is not None and exact_key
    job["repeat"] = "full" if exact else "prefix"
    job["prior_build_run"] = full if exact else first
    counts["repeats"] += 1
    counts["repeat_seconds"] += job["seconds"]
    counts[job["repeat"] + "_repeats"] += 1
    counts[job["repeat"] + "_repeat_seconds"] += job["seconds"]
    if token not in repeats:
        repeats[token] = {
            "element": token[0],
            "key": token[1],
            "first_run": first,
            "count": 0,
            "seconds": 0,
            "full_count": 0,
            "full_seconds": 0,
        }
    row = repeats[token]
    row["count"] += 1
    row["seconds"] += job["seconds"]
    if exact:
        row["full_count"] += 1
        row["full_seconds"] += job["seconds"]
    elif exact_key:
        built[token] = first, index


def _classify(runs, keys):
    built, pulled, repeats = {}, {}, {}
    summary = Counter()
    for index, run in enumerate(runs, 1):
        counts = run["counts"]
        counts["incomplete_sessions"] = int(run["session"] != "success")
        counts["cache_snapshots"] = int(run["has_cache_state"])
        for job in run["jobs"]:
            action = job["action"]
            counts[action + "s"] += 1
            counts[action + "_seconds"] += job["seconds"]
            evidence = job["evidence"] = _identity(job, keys)
            if evidence not in ("full", "prefix"):
                counts[evidence] += 1
            elif action == "pull":
                pulled[job["element"], job["key"]] = index
            else:
                _record_build(job, index, built, pulled, repeats, counts)
                counts["builds_" + job["transition"]] += 1
                if job["prior_pull_status"] == "SKIPPED":
                    counts["builds_after_skipped_pull"] += 1
                elif job["prior_pull_status"] in ("FAIL", "BUG"):
                    counts["builds_after_failed_pull"] += 1
        summary.update(counts)
    return summary, sorted(repeats.values(), key=lambda r: (-r["seconds"], -r["count"], r["element"], r["key"]))


def audit(pairs, *, days=None, deps="run", explain=None, limit=10):
    if not pairs:
        raise ValueError("Supply at least one snapshot and log pair")
    paths, span = snapshot_window([p for p, _ in pairs], days)
    selected = [(str(p), str(log)) for p, log in pairs[-len(paths) :]]
    runs, keys = _collect(selected, deps, explain)
    counts, ranking = _classify(runs, keys)
    for field in (
        "builds",
        "build_seconds",
        "pulls",
        "pull_seconds",
        "repeats",
        "repeat_seconds",
        "full_repeats",
        "full_repeat_seconds",
        "prefix_repeats",
        "prefix_repeat_seconds",
        "built_despite_cached",
        "built_after_pull",
        "no_longer_cached",
        "ambiguous",
        "missing",
        "mismatch",
        "builds_changed",
        "builds_unchanged",
        "builds_first_seen",
        "builds_unresolved",
        "builds_after_skipped_pull",
        "builds_after_failed_pull",
        "planned_cached",
        "planned_build",
        "planned_unknown",
        "planned_blocked",
        "failed",
        "skipped",
        "unobserved",
    ):
        counts.setdefault(field, 0)
    eligible = counts["planned_cached"] + counts["planned_build"]
    issues = [
        name
        for name in (
            "repeats",
            "built_despite_cached",
            "incomplete_sessions",
            "missing",
            "mismatch",
            "ambiguous",
            "planned_unknown",
            "planned_blocked",
            "failed",
            "unobserved",
        )
        if counts[name]
    ]
    return {
        "query": "cache-audit",
        "compatibility": runs[-1]["compatibility"],
        "format_version": 1,
        "deps": deps,
        "requested_days": days,
        "span_days": span,
        "explain": explain,
        "runs": runs,
        "issues": issues,
        "summary": {
            **counts,
            "runs": len(runs),
            "repeated_keys": len(ranking),
            "local_availability": counts["planned_cached"] / eligible if eligible else None,
        },
        "ranking": ranking[:limit],
    }

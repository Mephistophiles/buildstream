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
"""Estimate recurring strict rebuild work from consecutive graph snapshots."""

from collections import Counter, defaultdict

from .build_history import estimate
from .context import ContextSeries, build_context, require_context
from .costs import Work, dominated_work, ordered_graph, rank
from .impact import simulate
from .json_values import same_value
from .model import read_snapshot, snapshot_window
from .traversal import walk


def _local(old, new, name):
    for field in ("kind", "workspace", "source_info"):
        if not same_value(old.nodes[name][field], new.nodes[name][field]):
            return True
    return old.details is not None and new.details is not None and not same_value(old.details[name], new.details[name])


def _events(old, new, previous, order, adjacency, changed, comparable, costs):
    """Construct a DAG of plausible triggers for this interval.

    Job vertices carry cost. Zero-cost stage vertices forward a job and its
    runtime closure, even through unchanged intermediate keys. An independent
    change or uncertain input makes the job a new root, blocking upstream credit.
    """
    incoming, weights = {}, {}
    uncertain = set()
    for name in reversed(order):
        children = adjacency[name]
        runs = [child for child, roles in children if "run" in roles]
        if (
            name not in comparable
            or any(c in uncertain for c in runs)
            or runs != [child for child, roles in previous[name] if "run" in roles]
        ):
            uncertain.add(name)
        sources = [("stage", c) for c in runs if ("stage", c) in incoming]
        if name in changed:
            builds = [c for c, roles in children if "build" in roles]
            job = ("job", name)
            independent = previous[name] != children or _local(old, new, name) or any(c in uncertain for c in builds)
            incoming[job] = [] if independent else [("stage", c) for c in builds if ("stage", c) in incoming]
            weights[job] = costs.get(name, Work(1))
            sources.append(job)
        if sources:
            stage = ("stage", name)
            incoming[stage] = sources
            weights[stage] = Work()
    return incoming, weights


def _replay(new, roots, selected, incoming, edits, unmatched):
    """Cut declarations in the observed event DAG and drop disconnected jobs once."""
    remove, edges, roles = [], [], []
    for edit in edits:
        name, *rest = edit
        if name not in selected:
            continue
        if not rest:
            remove.append(name)
        elif (name, rest[0]) not in new.edges:
            continue
        elif len(rest) == 1:
            edges.append(edit)
        elif rest[1] in new.edges[name, rest[0]]:
            roles.append(edit)
        else:
            continue
        unmatched.discard(edit)
    if not (remove or edges or roles):
        return []
    edited = simulate(new, targets=roots, remove=remove, remove_edges=edges, remove_roles=roles)
    remaining = {n for n, _ in walk(edited.adjacency(), roots)}
    active = set()
    avoided = []
    for vertex, sources in incoming.items():
        kind, name = vertex
        role = "build" if kind == "job" else "run"
        if name in remaining and (
            not sources
            or any(
                source in active and (source[0] == "job" or role in edited.edges.get((name, source[1]), ()))
                for source in sources
            )
        ):
            active.add(vertex)
        elif kind == "job":
            avoided.append(name)
    return sorted(avoided)


def _load(path, roots, context):
    try:
        graph = read_snapshot(path, level="details")
        context.snapshot(graph.metadata)
        missing = set(roots) - graph.nodes.keys()
        if missing:
            raise ValueError("Missing selected targets: " + ", ".join(sorted(missing)))
        return graph, ordered_graph(graph, roots or graph.targets)
    except (OSError, ValueError) as error:
        raise ValueError(f"{path}: {error}") from error


def trends(
    paths, targets=(), *, days=None, limit=10, history=None, explain=None, remove=(), remove_edges=(), remove_roles=()
):
    paths, span = snapshot_window(paths, days)
    if len(paths) < 2:
        raise ValueError("--series requires at least two snapshots in the selected window")
    roots = sorted(set(targets))
    context = ContextSeries()
    old, (order, previous, parents) = _load(paths[0], roots, context)
    baseline = build_context(old.metadata)
    samples = list(history or ())
    medians = estimate((r["element"] for r in samples), samples, graphs=(old,))["elements"]
    if samples:
        context.add(samples[0].get("context", {}))
    costs = {name: Work(1, 1, row["median_seconds"]) for name, row in medians.items()}
    if not roots:
        roots = sorted(set(old.targets))
    edits = {(n,) for n in remove} | {tuple(e) for e in remove_edges} | {tuple(e) for e in remove_roles}
    unmatched = edits.copy()
    changes, comparisons, triggers = Counter(), Counter(), Counter()
    rebuilds, roles = defaultdict(Work), defaultdict(Work)
    total = avoided = Work()
    intervals = []
    seen = explain in parents
    details = old.details is not None
    for path in paths[1:]:
        new, (order, adjacency, current) = _load(path, roots, context)
        if samples and samples[0].get("context"):
            require_context(samples[0]["context"], new.metadata, allow_drift=True)
        if not targets and set(new.targets) != set(roots):
            raise ValueError(f"{path}: snapshot targets differ, select common roots with --target")
        details = details and new.details is not None
        shared = current.keys() & parents.keys()
        comparable = {n for n in shared if old.nodes[n]["key"] and new.nodes[n]["key"]}
        changed = {n for n in comparable if old.nodes[n]["key"] != new.nodes[n]["key"]}
        comparisons.update(n for n in comparable if current[n])
        incoming, weights = _events(old, new, previous, order, adjacency, changed, comparable, costs)
        totals, dominators = dominated_work(incoming, weights)
        observed = sum(weights.values(), Work())
        total += observed
        row = {
            "snapshot": path,
            "context": build_context(new.metadata),
            "added": len(current) - len(shared),
            "removed": len(parents) - len(shared),
            "unresolved": len(shared) - len(comparable),
            "comparable": len(comparable),
            "work": observed,
        }
        for name in changed:
            job = ("job", name)
            if current[name]:
                changes[name] += 1
                rebuilds[name] += totals[job]
            # Cutting one build role only prevents the job if every observed
            # trigger entered through that declaration.
            if len(incoming[job]) == 1:
                edge = name, incoming[job][0][1]
                triggers[edge] += 1
                roles[edge] += totals[job]
        if explain is not None:
            seen |= explain in current
            if explain in changed:
                affected = {("job", explain)}
                for vertex, parent in dominators.items():
                    if parent in affected:
                        affected.add(vertex)
                names = sorted(n for kind, n in affected if kind == "job")
                row["explanation"] = {
                    "elements": names,
                    "work": totals["job", explain],
                }
        if edits:
            names = _replay(new, roots, current, incoming, edits, unmatched)
            saved = sum((weights["job", name] for name in names), Work())
            avoided += saved
            row["avoided"] = {"elements": names, "work": saved}
        intervals.append(row)
        old, previous, parents = new, adjacency, current
    if explain is not None and not seen:
        raise ValueError(f"Element outside the selected graphs: {explain}")
    if unmatched:
        raise ValueError(
            "Removal absent from all selected transitions: " + ", ".join(" -> ".join(e) for e in sorted(unmatched))
        )
    # Project timings only after checking the whole window. A late
    # inventory change leaves key counts usable without a second traversal.
    decision = context.decision()
    timing_available = decision["status"] != "conflicting"

    def fields(work):
        return (work if timing_available else Work(work.count)).fields()

    for row in intervals:
        row.update(fields(row.pop("work")))
        if "explanation" in row:
            detail = row["explanation"]
            detail.update(fields(detail.pop("work")))
            detail["missing"] = [n for n in detail["elements"] if not timing_available or n not in costs]
        if "avoided" in row:
            saved = row["avoided"]
            saved.update(fields(saved.pop("work")))
    report = {
        "format_version": 1,
        "query": "optimize-series",
        "model": "strict-key-changes",
        "targets": roots,
        "baseline": paths[0],
        "baseline_context": baseline,
        "compatibility": decision,
        "span_days": span,
        "requested_days": days,
        "details_complete": details,
        "intervals": intervals,
        "summary": {
            "transitions": len(intervals),
            "changed_dependencies": len(rebuilds),
            "build_roles": len(roles),
            **fields(total),
        },
        "rebuilds": [
            {
                "element": n,
                "changes": changes[n],
                "comparable": comparisons[n],
                "current": bool(parents.get(n)),
                **fields(w),
            }
            for n, w in rebuilds.items()
        ],
        "build_roles": [
            {
                "from": p,
                "to": c,
                "intervals": triggers[p, c],
                "current": p in parents and "build" in old.edges.get((p, c), ()),
                **fields(w),
            }
            for (p, c), w in roles.items()
        ],
    }
    if explain is not None:
        report["explain"] = explain
    if edits:
        report["scenario"] = {"removals": [list(e) for e in sorted(edits)], "avoided": fields(avoided)}
    for field in ("rebuilds", "build_roles"):
        report[field] = rank(report[field], limit)
    report["limit"] = limit
    return report

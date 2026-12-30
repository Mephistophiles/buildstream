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
"""Rank candidates and simulate dependency changes on a captured graph."""

from dataclasses import replace

from bst_tools.core.json_input import BATCH_LIMIT

from . import suggestions, usage_review
from .build_history import estimate
from .costs import Work, exclusive_costs, ordered_graph, rank, rebuild_costs
from .impact import simulate
from .plan import plan_with_adjacency
from .trace import DEFAULT_LIMIT
from .traversal import ROLES, alternatives


def _origin(graph, parent, child):
    return (graph.provenance or {}).get(parent, {}).get("dependency_origins", {}).get(child)


def _work(names, costs):
    total = sum((costs[name] for name in names), Work())
    return {"elements": names, "missing": [n for n in names if not costs[n].covered], **total.fields()}


def _cold_plan(graph, targets, history, jobs, adjacency):
    result = plan_with_adjacency(graph, targets, cold=True, history=history, jobs=jobs, adjacency=adjacency)
    if not result["complete"]:
        raise ValueError("Cannot compare cold plans with blocked elements: " + ", ".join(result["blocked"]))
    timing = result.get("estimate", {})
    return {
        "count": len(result["build"]),
        "covered": timing.get("covered", 0),
        **{k: timing.get(k) for k in ("serial_seconds", "critical_path_seconds", "scheduled_seconds")},
    }


def _simulate(graph, targets, costs, remove, edges, roles):
    for name in remove:
        if name not in costs:
            raise ValueError(f"Element outside the selected graph: {name}")
    for parent, *_ in (*edges, *roles):
        if parent not in costs:
            raise ValueError(f"Consumer outside the selected graph: {parent}")
    return simulate(graph, targets=targets, remove=remove, remove_edges=edges, remove_roles=roles)


def _savings(before, after, lost, costs):
    def delta(field):
        if before[field] is not None and after.get(field) is not None:
            return before[field] - after[field]
        return None

    return {
        "avoided": _work(lost, costs),
        "critical_path_saved_seconds": delta("critical_path_seconds"),
        "scheduled_saved_seconds": delta("scheduled_seconds"),
    }


def _scenario(graph, edited, before, costs, history, jobs, explain, affected):
    targets = edited.targets
    order, adjacency, parents = ordered_graph(edited, targets)
    lost = sorted(costs.keys() - parents.keys())
    after = _cold_plan(edited, targets, history, jobs, adjacency)

    result = {
        "removed_elements": sorted(graph.nodes.keys() - edited.nodes.keys()),
        "removed_roles": [
            {"from": p, "to": c, "roles": sorted(kinds - edited.edges.get((p, c), frozenset()))}
            for (p, c), kinds in sorted(graph.edges.items())
            if kinds != edited.edges.get((p, c))
        ],
        "before": before,
        "after": after,
        "jobs": jobs,
        **_savings(before, after, lost, costs),
    }
    if explain is not None:
        _, remaining = rebuild_costs(order, adjacency, parents, costs, explain)
        result["rebuild_after"] = _work(remaining or [], costs)
        result["rebuild_avoided"] = _work(sorted(set(affected) - set(remaining or [])), costs)
    return result


def optimize(
    graph,
    targets=None,
    *,
    history=None,
    limit=10,
    explain=None,
    remove=(),
    remove_edges=(),
    remove_roles=(),
    jobs=None,
    suggest=False,
    suggest_build=None,
    traces=None,
    max_bytes=DEFAULT_LIMIT,
    max_total_bytes=BATCH_LIMIT,
):
    roots = sorted(set(targets or graph.targets))
    missing = set(roots) - graph.nodes.keys()
    if missing:
        raise ValueError("Unknown targets: " + ", ".join(sorted(missing)))
    if traces is not None and not suggest_build:
        raise ValueError("Trace review requires --suggest-build CONSUMER")
    manual = bool(remove or remove_edges or remove_roles)
    automatic = suggest or suggest_build is not None
    if automatic and manual:
        raise ValueError("Use suggestions separately from explicit removals")
    if suggest and suggest_build is not None:
        raise ValueError("Choose either --suggest or --suggest-build")
    if jobs is not None and (history is None or not (manual or automatic) or jobs < 1):
        raise ValueError("--jobs requires --build-history, a positive worker count and a simulation")
    order, adjacency, parents = ordered_graph(graph, roots)
    if suggest_build is not None and suggest_build not in parents:
        raise ValueError(f"Consumer outside the selected graph: {suggest_build}")
    if explain is not None and explain not in parents:
        raise ValueError(f"Element outside the selected graph: {explain}")
    timing = estimate(order, history or [], graphs=(graph,))
    decision = timing["compatibility"]
    measurements = {} if decision["status"] == "conflicting" else timing["elements"]
    costs = {n: Work(1, 1, measurements[n]["median_seconds"]) if n in measurements else Work(1) for n in order}
    ranking, affected = rebuild_costs(order, adjacency, parents, costs, explain)
    exclusive = exclusive_costs(order, parents, roots, costs)
    cuts = []
    for child, work in exclusive.items():
        parent, kinds = parents[child][0]
        cuts.append(
            {
                "from": parent,
                "to": child,
                "types": sorted(kinds),
                "origin": _origin(graph, parent, child),
                **work.fields(),
            }
        )

    positions = {n: i for i, n in enumerate(order)}
    redundant = []
    redundant_count = 0
    removable = {}
    for parent in sorted(order):
        if len(adjacency[parent]) < 2:
            continue
        for role in ROLES:
            for path in alternatives(adjacency, parent, role, positions=positions):
                redundant_count += 1
                if suggest:
                    removable.setdefault((parent, path[-1]), set()).add(role)
                if limit is not None and redundant_count > limit:
                    continue
                child = path[-1]
                redundant.append(
                    {
                        "from": parent,
                        "to": child,
                        "role": role,
                        "types": sorted(graph.edges[parent, child]),
                        "alternative": path,
                        "origin": _origin(graph, parent, child),
                        "serial_seconds": 0,
                    }
                )

    report = {
        "format_version": 1,
        "query": "optimize",
        "targets": roots,
        "model": "strict-cold",
        "limit": limit,
        "summary": {
            "elements": len(order),
            "covered": len(measurements),
            "dependencies": len(ranking),
            "cuts": len(cuts),
            "redundant_roles": redundant_count,
        },
        "rebuilds": rank(ranking, limit),
        "cuts": rank(cuts, limit),
        "redundant": redundant,
    }
    if history is not None:
        report["compatibility"] = decision
    if explain is not None:
        report["explanation"] = {"element": explain, **_work(affected, costs)}
    if not (manual or automatic):
        return report
    if automatic:
        eligible = None
        if traces is not None:
            report["usage"] = usage_review.collect(
                graph, suggest_build, traces, max_bytes=max_bytes, max_total_bytes=max_total_bytes
            )
            eligible = set(report["usage"]["eligible"])
        proposal = suggestions.select(
            graph, roots, adjacency, removable, exclusive, suggest_build, limit, eligible=eligible
        )
        report["suggestions"] = proposal
        if not proposal["edits"]:
            if traces is not None:
                usage_review.effects(report["usage"], graph, graph)
            return report
    before = _cold_plan(graph, roots, history, jobs, adjacency)

    def compare(roles):
        edited = _simulate(graph, roots, costs, remove, remove_edges, roles)
        return edited, _scenario(graph, edited, before, costs, history, jobs, explain, affected)

    def individual_savings(child, lost):
        # Without timing or a rebuild query, the exclusive paths are sufficient.
        if history is None and explain is None:
            return _savings(before, {}, lost, costs)
        view = suggestions.without_build(adjacency, suggest_build, child)
        after = {}
        if history is not None:
            after = _cold_plan(replace(graph, cache_state=None), roots, history, jobs, view)
        result = _savings(before, after, lost, costs)
        if explain is not None:
            # Deletions preserve topological order. The ranking is discarded,
            # so only propagation along the surviving edges matters here.
            removed = set(lost)
            kept = [name for name in order if name not in removed]
            _, remaining = rebuild_costs(kept, view, parents, costs, explain)
            result["rebuild_avoided"] = _work(sorted(set(affected) - set(remaining or [])), costs)
        return result

    if automatic:
        edited, report["scenario"] = suggestions.evaluate(
            proposal, adjacency, compare, order=order, roots=roots, individual_savings=individual_savings
        )
        if traces is not None:
            usage_review.effects(report["usage"], graph, edited)
    else:
        _, report["scenario"] = compare(remove_roles)
    return report

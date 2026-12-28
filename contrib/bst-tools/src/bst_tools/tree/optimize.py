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
"""Rank rebuild exposure and review dependency edits without modifying a project."""

import json
import shlex
from dataclasses import replace

from bst_tools.core.cli import positive_int

from . import suggestions, usage_review
from .adapter import capture
from .build_history import estimate, read_history
from .cli_common import command, project_arguments
from .costs import Work, exclusive_costs, ordered_graph, rank, rebuild_costs
from .impact import simulate
from .input_diff import location
from .model import read_snapshot
from .plan import plan_with_adjacency
from .traversal import ROLES, alternatives
from .trends import trends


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
    measurements = estimate(order, history or [], graphs=(graph,))["elements"]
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
    if explain is not None:
        report["explanation"] = {"element": explain, **_work(affected, costs)}
    if not (manual or automatic):
        return report
    if automatic:
        eligible = None
        if traces is not None:
            report["usage"] = usage_review.collect(graph, suggest_build, traces)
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


def _seconds(value):
    return "unknown" if value is None else f"{value:g}s"


def _cost(row):
    value = _seconds(row["serial_seconds"])
    if row["serial_seconds"] is None and row["covered"]:
        value += f" ({_seconds(row['known_seconds'])} measured)"
    unit = "job" if row["count"] == 1 else "jobs"
    return f"{row['count']} {unit} · {row['covered']} timed · {value}"


def _render_suggestions(proposal):
    edits = proposal["edits"]
    lines = [f"\nSuggested edits ({len(edits)} of {proposal['total']})"]
    if proposal["mode"] == "review-build":
        lines.append("  Review only. Removing required build inputs can break the build.")
    elif edits:
        lines.append("  All removed roles have alternative paths after the combined edit.")
    for edit in edits:
        source = location(edit["origin"]) if edit["origin"] else "location unavailable"
        change = "/".join(edit["remaining"]) or "remove edge"
        lines.append(f"  {edit['from']} -> {edit['to']}   {'/'.join(edit['types'])} -> {change}   {source}")
        flags = ["--" + edit["action"], edit["from"], edit["to"]]
        if edit["remaining"]:
            flags.extend(edit["removed_roles"])
        lines.append("    Simulate   " + shlex.join(flags))
        lines.append("    Original path   " + " -> ".join(edit["path"]))
        for role, path in edit["alternatives"].items():
            lines.append(f"    {role} after batch   " + (" -> ".join(path) if path else "no remaining path"))
        if edit.get("lost_build_inputs"):
            lines.append("    Lost if applied alone   " + ", ".join(edit["lost_build_inputs"]))
        saved = edit["savings"]
        lines.append(
            "    Alone   "
            + _cost(saved["avoided"])
            + " avoided · critical path savings "
            + _seconds(saved["critical_path_saved_seconds"])
        )
        if saved["scheduled_saved_seconds"] is not None:
            lines.append("    Scheduled savings   " + _seconds(saved["scheduled_saved_seconds"]))
        if "rebuild_avoided" in saved:
            lines.append("    Rebuild work avoided alone   " + _cost(saved["rebuild_avoided"]))
    if proposal["lost_build_inputs"]:
        lines.append(
            "  Lost build inputs for " + proposal["consumer"] + "   " + ", ".join(proposal["lost_build_inputs"])
        )
    return lines


def render(report):
    summary = report["summary"]
    lines = [
        "Targets   " + ", ".join(report["targets"]),
        f"Cold graph · {summary['covered']}/{summary['elements']} timed · ranked by known work, then job count",
        f"\nStrict rebuild candidates ({summary['dependencies']} dependencies)",
    ]
    for row in report["rebuilds"]:
        lines.append(f"  {row['element']}   {_cost(row)}")
    lines.append(f"\nExclusive work if a whole edge is removed ({summary['cuts']} edges)")
    for row in report["cuts"]:
        source = " at " + location(row["origin"]) if row["origin"] else ""
        lines.append(f"  {row['from']} -> {row['to']} [{'/'.join(row['types'])}]   {_cost(row)}{source}")
    lines.append(f"\nPotentially redundant roles ({summary['redundant_roles']}, no cold jobs saved)")
    for row in report["redundant"]:
        source = " at " + location(row["origin"]) if row["origin"] else ""
        lines.append(
            f"  {row['from']} -> {row['to']} [{row['role']}]{source}   via " + " -> ".join(row["alternative"])
        )
    if "explanation" in report:
        row = report["explanation"]
        lines.append(f"\nChange to {row['element']}   {_cost(row)}")
        lines.append("  Rebuild   " + ", ".join(row["elements"]))
        if row["missing"]:
            lines.append("  No history   " + ", ".join(row["missing"]))
    if "usage" in report:
        lines.append("")
        lines.extend(usage_review.render(report["usage"]))
    if "suggestions" in report:
        lines.extend(_render_suggestions(report["suggestions"]))
    if "scenario" in report:
        scenario = report["scenario"]
        lines.append("\nCombined removal simulation")
        lines.extend("  - " + n for n in scenario["removed_elements"])
        for edge in scenario["removed_roles"]:
            lines.append(f"  - {edge['from']} -> {edge['to']} [{'/'.join(edge['roles'])}]")
        before, after = scenario["before"], scenario["after"]
        lines.append(f"  Jobs   {before['count']} -> {after['count']}")
        lines.append("  Cold work avoided   " + _cost(scenario["avoided"]))
        lines.extend("    - " + n for n in scenario["avoided"]["elements"])
        for field, title in (("critical_path", "Critical path"), ("scheduled", f"With {scenario['jobs']} workers")):
            if field == "scheduled" and not scenario["jobs"]:
                continue
            key = field + "_seconds"
            saved = scenario[field + "_saved_seconds"]
            change = "" if saved is None else f" ({abs(saved):g}s {'saved' if saved >= 0 else 'longer'})"
            lines.append(f"  {title}   {_seconds(before[key])} -> {_seconds(after[key])}{change}")
        if "rebuild_avoided" in scenario:
            lines.append("  Rebuild work avoided   " + _cost(scenario["rebuild_avoided"]))
            lines.extend("    - " + n for n in scenario["rebuild_avoided"]["elements"])
    lines.append("\nReview dependency configuration and functionality before editing. Independent savings overlap.")
    return "\n".join(lines)


def render_series(report):
    summary = report["summary"]
    span = report["span_days"]
    period = f" over {span} days" if span is not None else ""
    lines = [
        "Targets   " + ", ".join(report["targets"]),
        f"{summary['transitions']} transitions{period}   {report['baseline']} -> {report['intervals'][-1]['snapshot']}",
        "Changed strict keys   " + _cost(summary),
        "Excluded observations   "
        + " · ".join(
            f"{sum(row[field] for row in report['intervals'])} {field}" for field in ("added", "removed", "unresolved")
        ),
        f"\nIf a dependency key stays stable ({summary['changed_dependencies']} changed dependencies)",
    ]
    for row in report["rebuilds"]:
        suffix = "" if row["current"] else " (historical)"
        lines.append(f"  {row['element']}{suffix}   {row['changes']}/{row['comparable']} changes   {_cost(row)}")
    lines.append(f"\nConsumer work avoidable by removing a build role ({summary['build_roles']} candidates)")
    for row in report["build_roles"]:
        suffix = "" if row["current"] else " (historical)"
        lines.append(f"  {row['from']} -> {row['to']}{suffix}   {row['intervals']} intervals   {_cost(row)}")
    if "explain" in report:
        lines.append("\nChanges to " + report["explain"])
        for row in report["intervals"]:
            if "explanation" in row:
                detail = row["explanation"]
                lines.append(f"  {row['snapshot']}   {_cost(detail)}   " + ", ".join(detail["elements"]))
                if detail["missing"]:
                    lines.append("    No history   " + ", ".join(detail["missing"]))
    if "scenario" in report:
        lines.append("\nCombined removal estimate   " + _cost(report["scenario"]["avoided"]))
        for row in report["intervals"]:
            if row["avoided"]["count"]:
                lines.append(f"  {row['snapshot']}   " + ", ".join(row["avoided"]["elements"]))
    if not report["details_complete"]:
        lines.append("Some snapshots lack --details. Independent input changes may be hidden.")
    lines.append(
        "Changed keys estimate serial work. Actual builds can differ. Candidates overlap. Review before editing."
    )
    return "\n".join(lines)


def configure(parser):
    parser.description = "Rank dependency costs and simulate edits without changing YAML or artifacts."
    parser.add_argument("targets", nargs="*", metavar="TARGET")
    parser.add_argument("--target", action="append", default=[], help="Select an exact root (repeatable)")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--snapshot", metavar="FILE", help="Read a graph offline (- for stdin)")
    source.add_argument("--series", nargs="+", metavar="FILE", help="Compare consecutive snapshots, oldest first")
    usage_review.trace_argument(parser)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--suggest", action="store_true", help="Suggest edits preserving all dependency roles")
    mode.add_argument(
        "--suggest-build", metavar="CONSUMER", help="Review dropping direct build inputs of one consumer"
    )
    parser.add_argument(
        "--provenance", action="store_true", help="Capture live YAML locations with the private backend"
    )
    parser.add_argument(
        "--days", type=positive_int, help="Look back N days from the last YYYY-MM-DD-prefixed snapshot"
    )
    parser.add_argument("--build-history", metavar="FILE", help="Use successful job medians for cost estimates")
    parser.add_argument("--explain", metavar="ELEMENT", help="List rebuild candidates for a key change")
    count = parser.add_mutually_exclusive_group()
    count.add_argument(
        "--top",
        type=positive_int,
        default=10,
        help="Maximum rows per section and edits per suggested batch (default: 10)",
    )
    count.add_argument("--all", action="store_true", help="Include every row")
    parser.add_argument("--remove", action="append", default=[], metavar="ELEMENT")
    parser.add_argument("--remove-edge", action="append", default=[], nargs=2, metavar=("FROM", "TO"))
    parser.add_argument("--remove-role", action="append", default=[], nargs=3, metavar=("FROM", "TO", "ROLE"))
    parser.add_argument("-j", "--jobs", type=positive_int, help="Compare parallel schedules for the combined edit")
    parser.add_argument("--check", action="store_true", help="Exit 1 for potentially redundant roles")
    project_arguments(parser)


def run(args):
    if args.trace:
        usage_review.validate_trace_options(args)
    targets = list(dict.fromkeys(args.targets + args.target))
    if (args.snapshot or args.series) and (args.directory or args.option):
        raise ValueError("Offline inputs cannot be combined with live project options")
    if args.provenance and (args.series or args.snapshot):
        raise ValueError("--provenance requires a live project")
    if (args.suggest or args.suggest_build is not None) and args.series:
        raise ValueError("Suggestions require a single graph")
    if args.days is not None and not args.series:
        raise ValueError("--days requires --series")
    options = {
        "history": read_history(args.build_history) if args.build_history else None,
        "limit": None if args.all else args.top,
        "explain": args.explain,
        "remove": args.remove,
        "remove_edges": args.remove_edge,
        "remove_roles": args.remove_role,
    }
    if args.series:
        if args.check or args.jobs:
            raise ValueError("--check and --jobs apply to single graphs only")
        report = trends(args.series, targets, days=args.days, **options)
        display = render_series
    else:
        if args.snapshot:
            graph = read_snapshot(args.snapshot)
        else:
            if not targets:
                raise ValueError("Supply a target, --snapshot or --series")
            graph = capture(
                targets,
                args.directory,
                args.option,
                timeout=args.timeout,
                output_limit=args.output_limit,
                provenance=args.provenance,
            )
        report = optimize(
            graph,
            targets if args.snapshot else None,
            jobs=args.jobs,
            suggest=args.suggest,
            suggest_build=args.suggest_build,
            traces=usage_review.streams(args.trace) if args.trace else None,
            **options,
        )
        display = render
    print(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) if args.format == "json" else display(report)
    )
    return 1 if args.check and report["summary"]["redundant_roles"] else 0


def main(argv=None):
    return command("bst-optimize", configure, run, argv, intermixed=True)

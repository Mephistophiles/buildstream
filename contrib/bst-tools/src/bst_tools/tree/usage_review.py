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
"""Trace-constrained build role simulations shared by impact and optimization."""

import sys
from dataclasses import replace

from .build_history import estimate
from .impact import build_input_changes, simulate, simulation_report
from .traversal import walk
from .usage import analyze


def trace_argument(parser):
    parser.add_argument(
        "--trace",
        action="append",
        metavar="JSONL",
        help="Restrict --suggest-build to unobserved inputs in every journal (repeatable, - for stdin)",
    )


def validate_trace_options(args):
    if not args.snapshot or not args.suggest_build:
        raise ValueError("--trace requires --snapshot and --suggest-build CONSUMER")
    if args.remove or args.remove_edge or args.remove_role or args.check:
        raise ValueError("Use trace review separately from explicit removals and --check")
    if [args.snapshot, *args.trace].count("-") > 1:
        raise ValueError("Only one input may read stdin")


def streams(paths):
    for path in paths:
        if path == "-":
            yield sys.stdin.buffer
        else:
            with open(path, "rb") as stream:
                yield stream


def collect_attempts(graph, traces, *, consumer=None, consumers=None):
    """Replay once per journal, retaining only direct provider statuses and coverage."""
    attempts = {}
    runs = set()
    for stream in traces:
        usage = analyze(stream, graph=graph, consumer=consumer, consumers=consumers)
        run_id = usage["run_id"]
        if run_id in runs:
            raise ValueError(f"Duplicate trace run: {run_id}")
        runs.add(run_id)
        for item in usage["attempts"]:
            statuses = {row["provider"]: row["status"] for row in item["dependencies"] if "build" in row["roles"]}
            attempts.setdefault(item["element"], []).append(
                {
                    "run_id": run_id,
                    "bst_version": usage["bst_version"],
                    "observer": usage["observer"],
                    "targets": sorted(usage["targets"]),
                    "exit_code": usage["exit_code"],
                    **{k: item[k] for k in ("attempt", "status", "coverage", "gaps", "unresolved", "action_count")},
                    "providers": statuses,
                }
            )
    if not runs:
        raise ValueError("Trace review requires at least one matching attempt")
    return attempts, runs


def collect(graph, consumer, traces):
    """Intersect unfiltered, key-checked reviews before ranking or limiting edits."""
    by_consumer, _ = collect_attempts(graph, traces, consumer=consumer)
    attempts = by_consumer[consumer]
    eligible = set(attempts[0]["providers"])
    for item in attempts:
        eligible.intersection_update(name for name, status in item["providers"].items() if status == "unobserved")
    return {
        "advisory": True,
        "consumer": consumer,
        "key": graph.nodes[consumer]["key"],
        "attempts": attempts,
        "eligible": sorted(eligible),
    }


def effects(review, graph, edited):
    """Keep local lost inputs separate from jobs that disappear across all roots."""
    consumer = review["consumer"]
    review["edits"] = [
        {
            "provider": name,
            "before": sorted(graph.edges[consumer, name]),
            "after": sorted(edited.edges.get((consumer, name), ())),
        }
        for name in review["eligible"]
        if graph.edges[consumer, name] != edited.edges.get((consumer, name))
    ]
    review["build_inputs"] = build_input_changes(graph, edited, consumer)


def impact_report(graph, consumer, traces, *, targets=None, scope="all", history=None):
    roots = sorted(set(targets or graph.targets))
    missing = set(roots) - graph.nodes.keys()
    if missing:
        raise ValueError("Unknown targets: " + ", ".join(sorted(missing)))
    before = {name for name, _ in walk(graph.adjacency(), roots)}
    if consumer not in before:
        raise ValueError(f"Consumer outside the selected graph: {consumer}")
    review = collect(graph, consumer, traces)
    roles = [(consumer, name, "build") for name in review["eligible"]]
    edited = simulate(graph, targets=roots, remove_roles=roles) if roles else replace(graph, targets=roots)
    report = simulation_report(graph, edited, scope=scope)
    effects(review, graph, edited)
    report["usage"] = review
    if history is not None:
        after = {name for name, _ in walk(edited.adjacency(), roots)}
        report["estimate"] = estimate(sorted(before - after), history, graphs=(graph,))
    return report


def render(review):
    lines = [
        f"Trace review for {review['consumer']}   {len(review['eligible'])} eligible build role(s)",
        "Advisory only. Validate by rebuilding and testing in a disposable copy.",
    ]
    for item in review["attempts"]:
        gaps = ", ".join(item["gaps"]) or "selected syscalls only"
        lines.append(
            f"  {item['run_id']} #{item['attempt']}   {item['status']}   coverage {item['coverage']} ({gaps})"
        )
        for name, status in item["providers"].items():
            lines.append(f"    {status:<12} {name}")
    if not review["edits"]:
        lines.append("  No build roles selected for simulation.")
    for edit in review["edits"]:
        remaining = "+".join(edit["after"]) or "remove edge"
        lines.append(f"  {edit['provider']}   {'+'.join(edit['before'])} -> {remaining}")
    for name in review["build_inputs"]["removed"]:
        lines.append(f"    Lost build input   {name}")
    for row in review["build_inputs"]["retained"]:
        lines.append("    Surviving build path   " + " -> ".join(row["path"]))
    return lines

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

from dataclasses import replace

from bst_tools.core.json_input import BATCH_LIMIT, Budget

from .build_history import estimate
from .impact import build_input_changes, simulate, simulation_report
from .trace import DEFAULT_LIMIT
from .traversal import walk
from .usage import summarize


def collect_attempts(
    graph,
    traces,
    *,
    consumer=None,
    consumers=None,
    side="current",
    max_bytes=DEFAULT_LIMIT,
    max_total_bytes=BATCH_LIMIT,
):
    """Replay once per journal, retaining only direct provider statuses and coverage."""
    attempts = {}
    runs = set()
    batch = Budget(max_total_bytes)
    for number, stream in enumerate(traces, 1):
        try:
            usage = summarize(
                stream, graph=graph, consumer=consumer, consumers=consumers, limit=max_bytes, batch=batch
            )
            run_id = usage["run_id"]
            if run_id in runs:
                raise ValueError(f"Duplicate trace run: {run_id}")
        except ValueError as exc:
            name = getattr(stream, "name", None)
            source = f" ({name!r})" if name is not None else ""
            raise ValueError(f"{side} trace {number}{source}: {exc}") from exc
        runs.add(run_id)
        for item in usage["attempts"]:
            attempts.setdefault(item["element"], []).append(
                {
                    "run_id": run_id,
                    "bst_version": usage["bst_version"],
                    "compatibility": usage["compatibility"],
                    "observer": usage["observer"],
                    "targets": sorted(usage["targets"]),
                    "exit_code": usage["exit_code"],
                    **{k: item[k] for k in ("attempt", "status", "coverage", "gaps", "unresolved", "action_count")},
                    **({"syscall_coverage": item["syscall_coverage"]} if "syscall_coverage" in item else {}),
                    "providers": item["providers"],
                }
            )
    if not runs:
        raise ValueError("Trace review requires at least one matching attempt")
    return attempts, runs


def collect(graph, consumer, traces, *, max_bytes=DEFAULT_LIMIT, max_total_bytes=BATCH_LIMIT):
    """Intersect unfiltered, key-checked reviews before ranking or limiting edits."""
    by_consumer, _ = collect_attempts(
        graph, traces, consumer=consumer, max_bytes=max_bytes, max_total_bytes=max_total_bytes
    )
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


def impact_report(
    graph,
    consumer,
    traces,
    *,
    targets=None,
    scope="all",
    history=None,
    max_bytes=DEFAULT_LIMIT,
    max_total_bytes=BATCH_LIMIT,
):
    roots = sorted(set(targets or graph.targets))
    missing = set(roots) - graph.nodes.keys()
    if missing:
        raise ValueError("Unknown targets: " + ", ".join(sorted(missing)))
    before = {name for name, _ in walk(graph.adjacency(), roots)}
    if consumer not in before:
        raise ValueError(f"Consumer outside the selected graph: {consumer}")
    review = collect(graph, consumer, traces, max_bytes=max_bytes, max_total_bytes=max_total_bytes)
    roles = [(consumer, name, "build") for name in review["eligible"]]
    edited = simulate(graph, targets=roots, remove_roles=roles) if roles else replace(graph, targets=roots)
    report = simulation_report(graph, edited, scope=scope)
    effects(review, graph, edited)
    report["usage"] = review
    if history is not None:
        after = {name for name, _ in walk(edited.adjacency(), roots)}
        report["estimate"] = estimate(sorted(before - after), history, graphs=(graph,))
    return report

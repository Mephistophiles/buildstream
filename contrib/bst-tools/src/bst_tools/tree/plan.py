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
"""Estimate local BuildStream work from a strict graph and its observed cache states."""

import heapq
from collections import defaultdict, deque

from .build_history import estimate
from .traversal import walk


def _action(node, state, cold, retry_failed):
    if node["kind"] == "junction" or state in ("junction", "no reference", "inconsistent"):
        return "blocked"
    if cold:
        return "build"
    if state == "cached":
        return "cached"
    if state == "failed":
        return "build" if retry_failed else "blocked"
    if state in ("buildable", "fetch needed") or (state == "waiting" and node["key"] is not None):
        return "build"
    return "unknown"


def requirements(graph, targets, deps, cold, retry_failed, *, pulled=(), adjacency=None):
    # A cached artifact can still need runtime dependencies when staged.
    # Model those two milestones separately. Only the artifact task costs time.
    if adjacency is None:
        adjacency = graph.adjacency()
    if deps == "build":
        seeds = [(child, root, "build") for root in targets for child, roles in adjacency[root] if "build" in roles]
    elif deps == "all":
        seeds = [(name, None, "all") for name, _ in walk(adjacency, targets)]
    else:
        seeds = [(name, None, "target") for name in targets]

    queue = deque((name, deps != "none", parent, via) for name, parent, via in seeds)
    tasks = {}
    rows = {}
    while queue:
        name, runtime, parent, via = queue.popleft()
        if name not in rows:
            state = graph.cache_state[name] if graph.cache_state is not None else None
            # A successful remote hit satisfies the artifact, but consumers still stage its runtime closure.
            action = "pull" if name in pulled else _action(graph.nodes[name], state, cold, retry_failed)
            rows[name] = {
                "key": graph.nodes[name]["key"],
                "state": state,
                "action": action,
                "required_by": parent,
                "via": via,
            }
            requires = tasks[name, "artifact"] = []
            if action == "build":
                for child, roles in adjacency[name]:
                    if "build" in roles:
                        requires.append((child, "runtime"))
                        queue.append((child, True, name, "build"))
        if runtime and (name, "runtime") not in tasks:
            requires = tasks[name, "runtime"] = [(name, "artifact")]
            for child, roles in adjacency[name]:
                if "run" in roles:
                    requires.append((child, "runtime"))
                    queue.append((child, True, name, "run"))
    return rows, tasks


def _schedule(tasks, durations, jobs=None):
    """Run a deterministic list schedule, resolving zero-cost milestones immediately."""
    waiting = {}
    consumers = defaultdict(list)
    ready = []
    running = []
    order = []
    for task, prerequisites in tasks.items():
        waiting[task] = len(prerequisites)
        for dependency in prerequisites:
            consumers[dependency].append(task)

    def enqueue(task):
        name, phase = task
        cost = durations.get(name, 0) if phase == "artifact" else 0
        heapq.heappush(ready, (cost > 0, task, cost))

    def complete(task):
        for consumer in consumers[task]:
            waiting[consumer] -= 1
            if not waiting[consumer]:
                enqueue(consumer)

    for task, count in waiting.items():
        if not count:
            enqueue(task)
    now = 0
    while ready or running:
        while ready and (not ready[0][0] or jobs is None or len(running) < jobs):
            _, task, cost = heapq.heappop(ready)
            order.append(task)
            if cost:
                heapq.heappush(running, (now + cost, task))
            else:
                complete(task)
        if running:
            now = running[0][0]
            while running and running[0][0] == now:
                complete(heapq.heappop(running)[1])
    if len(order) != len(tasks):
        raise ValueError("Dependency cycle in the required build or runtime tasks")
    return [name for name, phase in order if phase == "artifact"], now


def plan(graph, targets=None, *, deps="run", cold=False, retry_failed=False, history=None, jobs=None):
    return plan_with_adjacency(graph, targets, deps=deps, cold=cold, retry_failed=retry_failed, history=history, jobs=jobs)


def plan_with_adjacency(
    graph, targets, *, adjacency=None, deps="run", cold=False, retry_failed=False,
    history=None, jobs=None, comparison_graphs=None,
):
    """Use a comparison-local view of the declarations when simulating edits."""
    if deps not in ("run", "build", "all", "none"):
        raise ValueError(f"Unknown build selection: {deps}")
    targets = sorted(set(targets or graph.targets))
    absent = set(targets) - graph.nodes.keys()
    if absent:
        raise ValueError("Targets absent from snapshot: " + ", ".join(sorted(absent)))
    if not cold and graph.cache_state is None:
        raise ValueError("No cache observations. Capture with bst-snapshot --cache-state or simulate with --cold")
    if jobs is not None and (jobs < 1 or history is None):
        raise ValueError("--jobs requires --build-history and a positive worker count")
    rows, tasks = requirements(graph, targets, deps, cold, retry_failed, adjacency=adjacency)
    order, _ = _schedule(tasks, {})
    groups = {action: [] for action in ("build", "cached", "blocked", "unknown")}
    for name in order:
        groups[rows[name]["action"]].append(name)
    complete = not (groups["blocked"] or groups["unknown"])
    report = {
        "format_version": 1,
        "query": "plan",
        "cache_source": "cold" if cold else "snapshot",
        "targets": targets,
        "deps": deps,
        "cold": cold,
        "retry_failed": retry_failed,
        "complete": complete,
        "elements": rows,
        **groups,
    }
    if history is not None:
        timing = estimate(groups["build"], history, graphs=comparison_graphs or (graph,))
        timing["critical_path_seconds"] = None
        if not complete:
            timing["serial_seconds"] = None
        if jobs is not None:
            timing.update(jobs=jobs, scheduled_seconds=None)
        if timing["serial_seconds"] is not None:
            durations = {name: item["median_seconds"] for name, item in timing["elements"].items()}
            _, timing["critical_path_seconds"] = _schedule(tasks, durations)
            if jobs is not None:
                _, timing["scheduled_seconds"] = _schedule(tasks, durations, jobs)
        report["estimate"] = timing
    return report

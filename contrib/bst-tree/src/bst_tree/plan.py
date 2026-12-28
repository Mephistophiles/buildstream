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
import json
from collections import defaultdict, deque

from bst_tools_core.cli import positive_int

from .adapter import capture
from .build_history import estimate, read_history, render_estimate
from .build_log import compare_log, read_log, render_actual
from .cli_common import command, project_arguments
from .model import read_snapshot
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


def requirements(graph, targets, deps, cold, retry_failed, *, pulled=()):
    # A cached artifact can still need runtime dependencies when staged.
    # Model those two milestones separately. Only the artifact task costs time.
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
    rows, tasks = requirements(graph, targets, deps, cold, retry_failed)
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
        timing = estimate(groups["build"], history, graphs=(graph,))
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


def render(report):
    lines = [
        f"Build plan ({report['cache_source']}, deps={report['deps']})   " + ", ".join(report["targets"]),
        "   ".join(f"{len(report[k])} {k}" for k in ("build", "cached", "blocked", "unknown")),
    ]
    if not report["complete"]:
        lines.append("Incomplete plan. Resolve blocked or unknown states before relying on totals.")
    for action in ("blocked", "unknown", "build", "cached"):
        for name in report[action]:
            row = report["elements"][name]
            reason = row["via"]
            if row["required_by"]:
                reason += " of " + row["required_by"]
            state = row["state"] or "unobserved"
            lines.append(f"  {action:<8} {name}  [{state}]  {reason}")
    if "estimate" in report:
        lines.append(render_estimate(report["estimate"]))
    lines.append("Strict local model. Remote artifacts, transfers and scheduler overhead are excluded.")
    return "\n".join(lines)


def configure(parser):
    parser.description = "Plan strict local builds without building or pulling artifacts."
    parser.add_argument("targets", nargs="*", metavar="TARGET", help="Live targets or exact roots in a snapshot")
    inputs = parser.add_mutually_exclusive_group()
    inputs.add_argument("--snapshot", metavar="FILE", help="Use saved cache observations (- reads stdin)")
    inputs.add_argument("--from-plan", metavar="FILE", help="Compare a saved JSON plan with --actual")
    inputs.add_argument(
        "--run",
        dest="runs",
        nargs=2,
        metavar=("SNAPSHOT", "LOG"),
        action="append",
        help="Analyze a pre-build snapshot and scheduler log, repeat oldest first for rerun comparisons",
    )
    planning_arguments(parser)
    parser.add_argument(
        "--check",
        action="store_true",
        help="Exit 1 for pending work, --actual discrepancies or incomplete --run evidence",
    )
    project_arguments(parser)


def planning_arguments(parser):
    parser.add_argument("--actual", metavar="LOG", help="Compare a pre-build prediction with one bst --log-file log")
    parser.add_argument(
        "--deps",
        "-d",
        choices=("run", "build", "all", "none"),
        help="Initial bst build dependency selection (default: run)",
    )
    parser.add_argument("--cold", action="store_true", help="Simulate an empty artifact cache")
    parser.add_argument("--retry-failed", action="store_true", help="Count failed artifacts as retry candidates")
    parser.add_argument("--build-history", metavar="FILE", help="Estimate work from successful job times")
    parser.add_argument(
        "--jobs", "-j", type=positive_int, help="Simulate N workers, or supply actual builder capacity with --run"
    )


def predict(args):
    if args.snapshot:
        if args.directory or args.option:
            raise ValueError("--snapshot cannot be combined with live project options")
        graph = read_snapshot(args.snapshot, level="graph")
    else:
        if not args.targets:
            raise ValueError("Supply a target or --snapshot")
        graph = capture(
            args.targets,
            args.directory,
            args.option,
            cache_state=True,
            timeout=args.timeout,
            output_limit=args.output_limit,
        )
    report = plan(
        graph,
        args.targets if args.snapshot else None,
        deps=args.deps or "run",
        cold=args.cold,
        retry_failed=args.retry_failed,
        jobs=args.jobs,
        history=read_history(args.build_history) if args.build_history else None,
    )
    if not args.cold and not args.snapshot:
        report["cache_source"] = "live"
    return report


def _names(value):
    return isinstance(value, list) and all(isinstance(name, str) and name.strip() for name in value)


def _count(value, minimum=0):
    return type(value) is int and value >= minimum


def _duration(value):
    return type(value) in (float, int) and value >= 0


def _validate_estimate(data):
    totals = ("known_seconds", "known_min_seconds", "known_max_seconds", "serial_seconds")
    if (
        not isinstance(data, dict)
        or not _count(data.get("selected"))
        or not _count(data.get("covered"))
        or not _names(data.get("missing"))
        or not _names(data.get("single_sample"))
        or not isinstance(data.get("elements"), dict)
        or not all(k in data for k in totals)
        or any(data.get(k) is not None and not _duration(data[k])
               for k in (*totals, "critical_path_seconds", "scheduled_seconds"))
        or not _count(data.get("jobs", 1), 1)
    ):
        raise ValueError("Invalid plan estimate")
    for name, row in data["elements"].items():
        if (
            not isinstance(row, dict)
            or not _count(row.get("samples"), 1)
            or not all(_duration(row.get(k)) for k in ("min_seconds", "median_seconds", "max_seconds"))
        ):
            raise ValueError(f"Invalid plan estimate for {name}")


def saved_plan(args):
    if not args.actual or any(
        (
            args.targets,
            args.directory,
            args.option,
            args.cold,
            args.retry_failed,
            args.jobs,
            args.deps,
            args.build_history,
        )
    ):
        raise ValueError("--from-plan requires --actual and cannot change the saved selection or estimates")
    with open(args.from_plan, encoding="utf-8") as stream:
        report = json.load(stream)
    if (
        not isinstance(report, dict)
        or report.get("query") != "plan"
        or type(report.get("format_version")) is not int
        or report["format_version"] != 1
    ):
        raise ValueError("Expected bst-plan JSON format_version 1")
    # Reject non-finite numbers even in extensions passed through to JSON consumers.
    json.dumps(report, allow_nan=False)
    targets = report.get("targets")
    if (
        not targets or not _names(targets) or len(set(targets)) != len(targets)
        or report.get("deps") not in ("run", "build", "all", "none")
        or report.get("cache_source") not in ("cold", "live", "snapshot")
        or type(report.get("cold")) is not bool
        or report["cold"] != (report["cache_source"] == "cold")
        or type(report.get("retry_failed")) is not bool
    ):
        raise ValueError("Invalid plan targets, selection or cache settings")
    if "estimate" in report:
        _validate_estimate(report["estimate"])
    rows = report.get("elements")
    if not isinstance(rows, dict) or type(report.get("complete")) is not bool:
        raise ValueError("Invalid plan elements or completeness")
    seen = set()
    for group in ("build", "cached", "blocked", "unknown"):
        if group not in report or not isinstance(report[group], list):
            raise ValueError(f"Missing plan group: {group}")
        for name in report[group]:
            if not isinstance(name, str) or not name.strip() or name in seen:
                raise ValueError("Invalid or duplicate plan element")
            row = rows.get(name)
            if (
                not isinstance(row, dict)
                or row.get("action") != group
                or not isinstance(row.get("via"), str)
                or any(k not in row or not isinstance(row[k], (str, type(None))) for k in ("state", "required_by"))
                or not isinstance(row.get("key"), (str, type(None)))
            ):
                raise ValueError(f"Invalid plan entry: {name}")
            row.setdefault("key", None)  # Name-only plans predate key capture.
            seen.add(name)
    if seen != rows.keys() or report["complete"] != (not report["blocked"] and not report["unknown"]):
        raise ValueError("Inconsistent plan groups")
    if report["deps"] != "build" and not seen.issuperset(targets):
        raise ValueError("Plan targets absent from elements")
    return report


def run(args):
    if args.runs:
        from .build_timing import analyze_runs, render_timing

        if args.actual or args.directory or args.option:
            raise ValueError("--run cannot use --actual or live project options")
        report = analyze_runs(
            args.runs,
            targets=args.targets,
            deps=args.deps or "run",
            cold=args.cold,
            retry_failed=args.retry_failed,
            jobs=args.jobs,
            history=read_history(args.build_history) if args.build_history else None,
        )
        print(
            json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True)
            if args.format == "json"
            else render_timing(report)
        )
        return int(args.check and not report["complete"])
    if args.actual and not (args.snapshot or args.from_plan):
        raise ValueError("--actual requires a pre-build --snapshot or --from-plan")
    if args.actual == args.snapshot == "-":
        raise ValueError("Only one input may be read from stdin")
    report = saved_plan(args) if args.from_plan else predict(args)
    if args.actual:
        report["actual"] = compare_log(report, read_log(args.actual))
        changed = not report["actual"]["consistent"]
    else:
        changed = report["build"] or not report["complete"]
    if args.format == "json":
        print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        if not args.from_plan:
            print(render(report))
        if args.actual:
            print(render_actual(report["actual"]))
    return 1 if args.check and changed else 0


def main(argv=None):
    return command("bst-plan", configure, run, argv, intermixed=True)

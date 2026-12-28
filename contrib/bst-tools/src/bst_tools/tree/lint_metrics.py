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
"""Per-target growth budgets for pairs of BuildStream graphs."""

import json
import math
from decimal import Decimal
from fnmatch import fnmatchcase

from .context import key_evidence
from .costs import Work, ordered_graph, rebuild_costs
from .plan import plan
from .traversal import reachable

_LIMITS = {"max-increase", "max-percent"}
METRICS = {
    "runtime-growth": _LIMITS,
    "size-growth": _LIMITS,
    "critical-path-growth": _LIMITS,
    "rebuild-growth": _LIMITS | {"match", "exclude"},
}


def validate_budget(rule):
    limits = rule.keys() & _LIMITS
    if len(limits) != 1:
        raise ValueError(f"{rule['id']}: specify exactly one of max-increase or max-percent")
    field = limits.pop()
    value = rule[field]
    fractional = field == "max-percent" or rule["type"] == "critical-path-growth"
    if not (type(value) is int or (fractional and type(value) is float and math.isfinite(value))) or value < 0:
        raise ValueError(f"{rule['id']}: invalid nonnegative {field}")
    if rule["type"] == "rebuild-growth" and "match" not in rule:
        raise ValueError(f"{rule['id']}: match is required")


def read_sizes(path):
    """Only accept complete runtime reports with per-artifact identities."""
    with open(path, encoding="utf-8") as stream:
        data = json.load(stream)
    if (
        not isinstance(data, dict)
        or type(data.get("format_version")) is not int
        or data["format_version"] != 1
        or data.get("query") != "size"
        or data.get("scope") != "run"
        or not isinstance(data.get("coverage"), dict)
        or data["coverage"].get("complete") is not True
        or not isinstance(data.get("elements"), list)
    ):
        raise ValueError(f"{path}: expected a complete bst-du --scope run JSON report")
    sizes = {}
    for row in data["elements"]:
        if not isinstance(row, dict) or not isinstance(row.get("own"), dict) or "file_bytes" not in row["own"]:
            raise ValueError(f"{path}: invalid bst-du element")
        name, size = row.get("element"), row["own"].get("file_bytes")
        if (
            not isinstance(name, str)
            or not name
            or name in sizes
            or type(size) is not int
            or size < 0
            or "key" not in row
            or not isinstance(row.get("kind"), str)
        ):
            raise ValueError(f"{path}: invalid or duplicate element, regenerate the bst-du report")
        sizes[name] = (row["kind"], row["key"], size)
    return sizes


def _bytes(graph, names, report, strict_context):
    # Recompute membership per selected root, counting shared artifacts once.
    total = 0
    for name in sorted(names):
        node = graph.nodes[name]
        if name not in report or report[name][:2] != (node["kind"], node["key"]):
            raise ValueError(f"Missing or mismatched bst-du measurement for {name}")
        if (
            strict_context
            and node["kind"] not in ("stack", "junction")
            and key_evidence(node["key"], report[name][1]) != "full"
        ):
            raise ValueError(f"Unknown artifact identity for {name}. A full key is required with --strict-context")
        total += report[name][2]
    return total


def _critical_path(graph, root, history):
    if history is None:
        raise ValueError("critical-path-growth requires --build-history")
    result = plan(graph, [root], cold=True, history=history)
    seconds = result["estimate"]["critical_path_seconds"]
    if seconds is None:
        missing = result["blocked"] + result["estimate"]["missing"]
        raise ValueError(f"{root}: incomplete cold plan or missing build history: " + ", ".join(missing))
    return seconds


def _rebuilds(graph, root):
    order, adjacency, parents = ordered_graph(graph, [root])
    ranking, _ = rebuild_costs(order, adjacency, parents, dict.fromkeys(order, Work(count=1)), None)
    return {row["element"]: row["count"] for row in ranking}


def _row(rule, root, before, after, unit, **details):
    relative = "max-percent" in rule
    limit = rule["max-percent" if relative else "max-increase"]
    # Compare without dividing by the baseline. Growth from zero exceeds any percentage budget.
    delta = Decimal(str(after)) - Decimal(str(before))
    allowed = Decimal(str(limit))
    if relative:
        allowed *= Decimal(str(before)) / 100
    return {
        "id": rule["id"],
        "type": rule["type"],
        "severity": rule["severity"],
        "target": root,
        "scope": "run" if rule["type"] in ("size-growth", "runtime-growth") else "all",
        "unit": unit,
        "before": before,
        "after": after,
        "delta": float(delta) if unit == "seconds" else int(delta),
        "relative": relative,
        "limit": limit,
        "exceeded": delta > allowed,
        **details,
    }


def compare_metrics(old, new, rules, applied, history, sizes, *, strict_context=False):
    rows = []
    graphs = old, new
    adjacency = None
    roots = sorted({root for rule in rules for root in applied[rule["id"]]})
    for root in roots:
        runtime = rebuilds = critical = totals = None
        for rule in rules:
            if root not in applied[rule["id"]]:
                continue
            kind = rule["type"]
            if kind in ("runtime-growth", "size-growth") and runtime is None:
                if adjacency is None:
                    adjacency = [g.adjacency() for g in graphs]
                runtime = [reachable(adj, root, "run") for adj in adjacency]
            if kind == "runtime-growth":
                before, after = runtime
                rows.append(
                    _row(
                        rule,
                        root,
                        len(before) - 1,
                        len(after) - 1,
                        "dependencies",
                        added=sorted(after - before),
                        removed=sorted(before - after),
                    )
                )
            elif kind == "size-growth":
                if sizes is None:
                    raise ValueError("size-growth requires --baseline-size and --size")
                if totals is None:
                    totals = [
                        _bytes(g, names, report, strict_context) for g, names, report in zip(graphs, runtime, sizes)
                    ]
                rows.append(_row(rule, root, *totals, "bytes"))
            elif kind == "critical-path-growth":
                if critical is None:
                    critical = [_critical_path(g, root, history) for g in graphs]
                rows.append(_row(rule, root, *critical, "seconds"))
            elif kind == "rebuild-growth":
                if rebuilds is None:
                    rebuilds = [_rebuilds(g, root) for g in graphs]
                before, after = rebuilds
                for name in sorted(before.keys() | after.keys()):
                    if any(fnmatchcase(name, p) for p in rule["match"]) and not any(
                        fnmatchcase(name, p) for p in rule.get("exclude", ())
                    ):
                        rows.append(_row(rule, root, before.get(name, 0), after.get(name, 0), "candidates", to=name))
    return rows

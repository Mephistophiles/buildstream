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
"""Portable timings for successful BuildStream scheduler jobs."""

from collections import defaultdict
from datetime import timedelta
from statistics import median

from bst_tools.core.json_input import read_json

from .context import ContextSeries, require_context


def validate(data):
    if (
        not isinstance(data, dict)
        or type(data.get("format_version")) is not int
        or data["format_version"] not in (1, 2)
        or not isinstance(data.get("measurements"), list)
    ):
        raise ValueError("Expected build history format_version 1 or 2 with a measurements array")
    if data["format_version"] == 2:
        context = data.get("context")
        if not isinstance(context, dict):
            raise ValueError("Missing build history context")
        require_context(context, context)
    for index, row in enumerate(data["measurements"]):
        if not isinstance(row, dict) or set(row) - {"element", "seconds", "resolution_seconds"}:
            raise ValueError(f"Invalid build history measurement {index}")
        element = row.get("element")
        if (
            not isinstance(element, str)
            or not element.strip()
            or element.strip() != element
            or len(element.splitlines()) != 1
        ):
            raise ValueError(f"Invalid element in build history measurement {index}")
        for field in ("seconds", "resolution_seconds"):
            value = row.get(field, 0 if field == "resolution_seconds" else None)
            if type(value) not in (int, float) or not 0 <= value <= timedelta.max.total_seconds():
                raise ValueError(f"Invalid {field} in build history measurement {index}")
    if data["format_version"] == 2:
        return [dict(row, context=context) for row in data["measurements"]]
    return data["measurements"]


def read_history(path):
    return validate(read_json(path))


def check_history(history, graphs=(), *, strict=False):
    """Reject mixed or incompatible samples before calculating any medians."""
    series = ContextSeries()
    context = history[0].get("context") if history else None
    if context is None:
        if strict or any("context" in row for row in history):
            raise ValueError("Unscoped or mixed build history. Collect with bst-build-history --snapshot")
        if history:
            series.add({})
    else:
        if not isinstance(context, dict) or not context:
            raise ValueError("Invalid history context")
        require_context(context, context)
        series.add(context)
        for row in history:
            other = row.get("context")
            if other is not context:
                if not isinstance(other, dict):
                    raise ValueError("Mixed build history contexts")
                require_context(context, other, exact_plugins=True)
    for graph in graphs:
        if context:
            require_context(context, graph.metadata, exact_plugins=strict, allow_drift=not strict)
        series.add(graph.metadata)
    return series


def estimate(elements, history, *, edges=None, graphs=()):
    """Sum medians once per selected element. Only project a full selection with complete coverage."""
    if not isinstance(history, (tuple, list)):
        history = list(history)
    comparison = check_history(history, graphs)
    if not history:
        comparison.add({})
    decision = comparison.decision()
    names = list(dict.fromkeys(elements))
    samples = defaultdict(list)
    for row in history:
        samples[row["element"]].append(row)

    known = {}
    missing = []
    for name in names:
        rows = samples.get(name)
        if not rows:
            missing.append(name)
            continue
        times = [row["seconds"] for row in rows]
        known[name] = {
            "samples": len(rows),
            "median_seconds": median(times),
            "min_seconds": min(times),
            "max_seconds": max(row["seconds"] + row.get("resolution_seconds", 0) for row in rows),
        }

    def total(field):
        return sum(item[field] for item in known.values()) if known or not names else None

    comparable = not missing and decision["status"] != "conflicting"
    result = {
        "compatibility": decision,
        "selected": len(names),
        "covered": len(known),
        "missing": missing,
        "elements": known,
        "single_sample": [name for name, row in known.items() if row["samples"] == 1],
        "known_seconds": total("median_seconds"),
        "known_min_seconds": total("min_seconds"),
        "known_max_seconds": total("max_seconds"),
        "serial_seconds": total("median_seconds") if comparable else None,
    }
    if edges is not None:
        # rebuild_report already orders dependencies before consumers.
        result["critical_path_seconds"] = None
        if comparable:
            dependencies = defaultdict(list)
            for edge in edges:
                dependencies[edge["from"]].append(edge["to"])
            finish = {}
            for name in names:
                finish[name] = known[name]["median_seconds"] + max(
                    (finish[child] for child in dependencies[name]), default=0
                )
            result["critical_path_seconds"] = max(finish.values(), default=0)
    return result

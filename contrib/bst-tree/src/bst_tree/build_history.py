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

import json
import sys
from collections import defaultdict
from datetime import timedelta
from pathlib import Path
from statistics import median

from .build_log import events
from .cli_common import command
from .context import build_context, key_evidence, require_context
from .model import read_snapshot, write_json


def measurements(lines, graph=None):
    for event in events(lines):
        if event["action"] == "build" and event["status"] == "SUCCESS":
            if graph is not None:
                node = graph.nodes.get(event["element"])
                evidence = key_evidence(node.get("key") if node else None, event["key"])
                if evidence not in ("prefix", "full"):
                    raise ValueError(f"{event['element']}: {evidence} key evidence for history snapshot")
            yield {field: event[field] for field in ("element", "seconds", "resolution_seconds")}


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
    with open(path, encoding="utf-8") as stream:
        return validate(json.load(stream))


def check_history(history, graphs=(), *, strict=False):
    """Reject mixed or incompatible samples before calculating any medians."""
    context = history[0].get("context") if history else None
    if context is None:
        if strict or any("context" in row for row in history):
            raise ValueError("Unscoped or mixed build history. Collect with bst-build-history --snapshot")
        return
    if not isinstance(context, dict) or not context:
        raise ValueError("Invalid history context")
    require_context(context, context)
    for row in history:
        other = row.get("context")
        if other is not context:
            if not isinstance(other, dict):
                raise ValueError("Mixed build history contexts")
            require_context(context, other)
    for graph in graphs:
        require_context(context, graph.metadata)


def estimate(elements, history, *, edges=None, graphs=()):
    """Sum medians once per selected element. Only project a full selection with complete coverage."""
    if not isinstance(history, (tuple, list)):
        history = list(history)
    check_history(history, graphs)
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

    result = {
        "selected": len(names),
        "covered": len(known),
        "missing": missing,
        "elements": known,
        "single_sample": [name for name, row in known.items() if row["samples"] == 1],
        "known_seconds": total("median_seconds"),
        "known_min_seconds": total("min_seconds"),
        "known_max_seconds": total("max_seconds"),
        "serial_seconds": None if missing else total("median_seconds"),
    }
    if edges is not None:
        # rebuild_report already orders dependencies before consumers.
        result["critical_path_seconds"] = None
        if not missing:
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


def render_estimate(result):
    def duration(value):
        return "unknown" if value is None else f"{value:g}s"

    lines = [
        (
            f"Build history   {result['covered']}/{result['selected']} covered, "
            f"{len(result['single_sample'])} with one sample"
        ),
        "Serial work     " + duration(result["serial_seconds"]),
    ]
    if result["covered"]:
        lines.append(
            f"Covered work    {duration(result['known_seconds'])} "
            f"(sample range {duration(result['known_min_seconds'])} to {duration(result['known_max_seconds'])})"
        )
    if "critical_path_seconds" in result:
        lines.append("Critical path   " + duration(result["critical_path_seconds"]))
    if "scheduled_seconds" in result:
        lines.append(f"With {result['jobs']} worker(s)   " + duration(result["scheduled_seconds"]))
    if result["missing"]:
        lines.append("No history      " + ", ".join(result["missing"]))
    lines.append("Based on past job times. Cache hits, scheduling and work outside the selection are excluded.")
    return "\n".join(lines)


def configure(parser):
    parser.description = "Collect successful build durations from BuildStream --log-file logs."
    parser.add_argument("logs", nargs="+", metavar="LOG", help="Main log in default format (- reads stdin)")
    parser.add_argument("--snapshot", metavar="FILE", help="Bind log timings to a strict snapshot (history v2)")
    parser.add_argument("--merge", metavar="FILE", help="Include an existing history, using only new logs as inputs")
    parser.add_argument("-o", "--output", default="-", metavar="FILE", help="Replace atomically (default: stdout)")


def run(args):
    if args.logs.count("-") > 1:
        raise ValueError("Only one log may be read from stdin")
    if args.snapshot == "-" and "-" in args.logs:
        raise ValueError("Only one input may use stdin")
    if args.snapshot and args.output != "-" and Path(args.snapshot).resolve() == Path(args.output).resolve():
        raise ValueError("Output must differ from the history snapshot")
    graph = read_snapshot(args.snapshot, level="graph") if args.snapshot else None
    data = {"format_version": 2 if graph else 1, "measurements": []}
    if graph:
        data["context"] = build_context(graph.metadata)
        require_context(data["context"], data["context"])
    rows = data["measurements"]
    if args.merge:
        with open(args.merge, encoding="utf-8") as stream:
            previous = json.load(stream)
        validate(previous)
        if previous["format_version"] != data["format_version"]:
            raise ValueError("Cannot merge scoped and unscoped history")
        if graph:
            require_context(previous["context"], data["context"])
        rows.extend(previous["measurements"])
    for path in args.logs:
        if path == "-":
            new = list(measurements(sys.stdin, graph))
        else:
            if args.output != "-" and Path(path).resolve() == Path(args.output).resolve():
                raise ValueError("Output must differ from the input log")
            with open(path, encoding="utf-8") as stream:
                new = list(measurements(stream, graph))
        if not new:
            print(f"bst-build-history: {path}: no successful build jobs recognized", file=sys.stderr)
        rows.extend(new)
    validate(data)
    if args.output == "-":
        print(json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2))
    else:
        write_json(data, args.output)
    return 0


def main(argv=None):
    return command("bst-build-history", configure, run, argv)

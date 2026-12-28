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
import re
import sys
from collections import defaultdict
from datetime import timedelta
from pathlib import Path
from statistics import median

from .cli_common import command
from .model import write_json

# The default main log uses elapsed (whole seconds). Also accept elapsed-us.
# Nested plugin activities can say SUCCESS too. Only the scheduler prints
# the per-job log filename in the message column.
_BUILD = re.compile(
    r"^\[(\d+):([0-5]\d):([0-5]\d)(\.\d{6})?\]\[[^\]]*\]"
    r"\[\s*build:(.+?\.bst)\s*\]\s+SUCCESS\s+.+-build\.[^/]+\.log\s*$"
)


def measurements(lines):
    for line in lines:
        match = _BUILD.match(line)
        if match:
            hours, minutes, seconds, fraction, element = match.groups()
            yield {
                "element": element,
                "seconds": int(hours) * 3600 + int(minutes) * 60 + int(seconds) + float(fraction or 0),
                "resolution_seconds": 0.000001 if fraction else 1,
            }


def validate(data):
    if (
        not isinstance(data, dict)
        or type(data.get("format_version")) is not int
        or data["format_version"] != 1
        or not isinstance(data.get("measurements"), list)
    ):
        raise ValueError("Expected build history format_version 1 with a measurements array")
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
    return data["measurements"]


def read_history(path):
    with open(path, encoding="utf-8") as stream:
        return validate(json.load(stream))


def estimate(elements, history, *, edges=None):
    """Sum medians once per selected element. Only project a full selection with complete coverage."""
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
    parser.add_argument("--merge", metavar="FILE", help="Include an existing history, using only new logs as inputs")
    parser.add_argument("-o", "--output", default="-", metavar="FILE", help="Replace atomically (default: stdout)")


def run(args):
    if args.logs.count("-") > 1:
        raise ValueError("Only one log may be read from stdin")
    rows = read_history(args.merge) if args.merge else []
    for path in args.logs:
        if path == "-":
            new = list(measurements(sys.stdin))
        else:
            if args.output != "-" and Path(path).resolve() == Path(args.output).resolve():
                raise ValueError("Output must differ from the input log")
            with open(path, encoding="utf-8") as stream:
                new = list(measurements(stream))
        if not new:
            print(f"bst-build-history: {path}: no successful build jobs recognized", file=sys.stderr)
        rows.extend(new)
    data = {"format_version": 1, "measurements": rows}
    validate(data)
    if args.output == "-":
        print(json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2))
    else:
        write_json(data, args.output)
    return 0


def main(argv=None):
    return command("bst-build-history", configure, run, argv)

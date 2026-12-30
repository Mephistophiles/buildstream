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
"""Validate saved bst-plan reports and normalize legacy element keys."""

import json

from .context import validate_decision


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
        or any(
            data.get(k) is not None and not _duration(data[k])
            for k in (*totals, "critical_path_seconds", "scheduled_seconds")
        )
        or not _count(data.get("jobs", 1), 1)
    ):
        raise ValueError("Invalid plan estimate")
    if "compatibility" in data:
        validate_decision(data["compatibility"])
        forecasts = ("serial_seconds", "critical_path_seconds", "scheduled_seconds")
        if data["compatibility"]["status"] == "conflicting" and any(data.get(k) is not None for k in forecasts):
            raise ValueError("Unexpected forecast with conflicting build context")
    for name, row in data["elements"].items():
        if (
            not isinstance(row, dict)
            or not _count(row.get("samples"), 1)
            or not all(_duration(row.get(k)) for k in ("min_seconds", "median_seconds", "max_seconds"))
        ):
            raise ValueError(f"Invalid plan estimate for {name}")


def validate_plan(report):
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
        not targets
        or not _names(targets)
        or len(set(targets)) != len(targets)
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

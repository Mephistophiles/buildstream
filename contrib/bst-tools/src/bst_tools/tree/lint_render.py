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
"""Text presentation for dependency policy reports."""

from collections import Counter

from . import lint_usage
from .context import describe_context
from .input_diff import location
from .lint_metrics import METRICS


def render(report, limit=None):
    lines = []
    counts = Counter()

    def visible(item):
        key = item["target"], item["id"]
        counts[key] += 1
        return limit is None or counts[key] <= limit

    if "baseline" in report:
        limit = limit or 20
        delta = report["baseline"]
        conflicts = [k for k, v in delta["context"].items() if v == "conflicting"]
        if conflicts:
            lines.append("Warning: baseline context differs in " + ", ".join(conflicts))
        lines.append(
            f"Baseline: {delta['new']} new, {len(delta['existing'])} existing, {len(delta['resolved'])} resolved"
        )
    if "history_compatibility" in report:
        lines.append(describe_context(report["history_compatibility"]))
    if "usage" in report:
        lines.append("Trace review is advisory. Missing observations cannot prove a build dependency unused.")
        for row in report["usage"]:
            if row["skipped"]:
                lines.append(f"  Skipped {row['consumer']}   " + ", ".join(row["skipped"]))
            elif row["unknown_providers"]:
                lines.append(f"  Unknown for {row['consumer']}   " + ", ".join(row["unknown_providers"]))
    for item in sorted(report.get("metrics", []), key=lambda m: not m["exceeded"]):
        if not visible(item):
            continue
        status = item["severity"] if item["exceeded"] else "ok"
        subject = f" / {item['to']}" if "to" in item else ""
        budget = f"{item['limit']}%" if item["relative"] else f"{item['limit']} {item['unit']}"
        lines.append(
            f"{status} [{item['id']}] {item['target']}{subject} ({item['type']}) "
            f"{item['before']} -> {item['after']} {item['unit']} ({item['delta']:+}, allowed +{budget})"
        )
        if "size_evidence" in item:
            evidence = item["size_evidence"]
            evidence_counts = [
                ", ".join(f"{name}={n}" for name, n in sorted(evidence[side].items())) for side in ("before", "after")
            ]
            policy = "binding required" if evidence["required"] else "binding optional"
            lines.append(f"  Size evidence ({policy})   {evidence_counts[0]} -> {evidence_counts[1]}")
        if item.get("added"):
            added = item["added"]
            more = f" (+{len(added) - limit} more)" if len(added) > limit else ""
            lines.append("  Added: " + ", ".join(added[:limit]) + more)
    for item in report["findings"]:
        if item["type"] in METRICS or not visible(item):
            continue
        source = " at " + location(item["origin"]) if item["origin"] else ""
        path = " -> ".join(item["path"])
        if item["type"] == lint_usage.RULE:
            path = f"Unobserved build input   {path}"
            if "run" in item["types"]:
                path += "   retain runtime role"
        elif item["type"] == "redundant-dependency":
            path = (
                f"Review {item['from']} -> {item['to']}. Alternative: {path}. "
                "Check dependency configuration before removing the edge."
            )
        lines.append(f"{item['severity']} [{item['id']}] {item['target']} ({item['scope']}) {path}{source}")
        edge = item.get("changed_edge")
        if edge:
            origin = " at " + location(edge["origin"]) if edge["origin"] else ""
            lines.append(f"  Changed edge: {edge['from']} -> {edge['to']} [{'/'.join(edge['types'])}]{origin}")
    if limit is not None:
        for (root, rule), count in sorted(counts.items()):
            if count > limit:
                lines.append(f"[{rule}] {root}: {count - limit} more rows (use --format json for all)")
    for name, targets in report["applied"].items():
        if not targets:
            lines.append(f"Note: no selected target matched rule {name}")
    summary = report["summary"]
    lines.append(f"{summary['error']} errors, {summary['warning']} warnings")
    return "\n".join(lines)

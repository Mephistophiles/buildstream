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
"""Text presentation for individual and historical optimization reports."""

import shlex

from .context import describe_context
from . import usage_options
from .input_diff import location


def _seconds(value):
    return "unknown" if value is None else f"{value:g}s"


def _cost(row):
    value = _seconds(row["serial_seconds"])
    if row["serial_seconds"] is None and row["covered"]:
        value += f" ({_seconds(row['known_seconds'])} measured)"
    unit = "job" if row["count"] == 1 else "jobs"
    return f"{row['count']} {unit} · {row['covered']} timed · {value}"


def _render_suggestions(proposal):
    edits = proposal["edits"]
    lines = [f"\nSuggested edits ({len(edits)} of {proposal['total']})"]
    if proposal["mode"] == "review-build":
        lines.append("  Review only. Removing required build inputs can break the build.")
    elif edits:
        lines.append("  All removed roles have alternative paths after the combined edit.")
    for edit in edits:
        source = location(edit["origin"]) if edit["origin"] else "location unavailable"
        change = "/".join(edit["remaining"]) or "remove edge"
        lines.append(f"  {edit['from']} -> {edit['to']}   {'/'.join(edit['types'])} -> {change}   {source}")
        flags = ["--" + edit["action"], edit["from"], edit["to"]]
        if edit["remaining"]:
            flags.extend(edit["removed_roles"])
        lines.append("    Simulate   " + shlex.join(flags))
        lines.append("    Original path   " + " -> ".join(edit["path"]))
        for role, path in edit["alternatives"].items():
            lines.append(f"    {role} after batch   " + (" -> ".join(path) if path else "no remaining path"))
        if edit.get("lost_build_inputs"):
            lines.append("    Lost if applied alone   " + ", ".join(edit["lost_build_inputs"]))
        saved = edit["savings"]
        lines.append(
            "    Alone   "
            + _cost(saved["avoided"])
            + " avoided · critical path savings "
            + _seconds(saved["critical_path_saved_seconds"])
        )
        if saved["scheduled_saved_seconds"] is not None:
            lines.append("    Scheduled savings   " + _seconds(saved["scheduled_saved_seconds"]))
        if "rebuild_avoided" in saved:
            lines.append("    Rebuild work avoided alone   " + _cost(saved["rebuild_avoided"]))
    if proposal["lost_build_inputs"]:
        lines.append(
            "  Lost build inputs for " + proposal["consumer"] + "   " + ", ".join(proposal["lost_build_inputs"])
        )
    return lines


def render(report):
    summary = report["summary"]
    lines = [
        "Targets   " + ", ".join(report["targets"]),
        f"Cold graph · {summary['covered']}/{summary['elements']} timed · ranked by known work, then job count",
        f"\nStrict rebuild candidates ({summary['dependencies']} dependencies)",
    ]
    if "compatibility" in report:
        lines.insert(1, describe_context(report["compatibility"]))
    for row in report["rebuilds"]:
        lines.append(f"  {row['element']}   {_cost(row)}")
    lines.append(f"\nExclusive work if a whole edge is removed ({summary['cuts']} edges)")
    for row in report["cuts"]:
        source = " at " + location(row["origin"]) if row["origin"] else ""
        lines.append(f"  {row['from']} -> {row['to']} [{'/'.join(row['types'])}]   {_cost(row)}{source}")
    lines.append(f"\nPotentially redundant roles ({summary['redundant_roles']}, no cold jobs saved)")
    for row in report["redundant"]:
        source = " at " + location(row["origin"]) if row["origin"] else ""
        lines.append(
            f"  {row['from']} -> {row['to']} [{row['role']}]{source}   via " + " -> ".join(row["alternative"])
        )
    if "explanation" in report:
        row = report["explanation"]
        lines.append(f"\nChange to {row['element']}   {_cost(row)}")
        lines.append("  Rebuild   " + ", ".join(row["elements"]))
        if row["missing"]:
            lines.append("  No history   " + ", ".join(row["missing"]))
    if "usage" in report:
        lines.append("")
        lines.extend(usage_options.render(report["usage"]))
    if "suggestions" in report:
        lines.extend(_render_suggestions(report["suggestions"]))
    if "scenario" in report:
        scenario = report["scenario"]
        lines.append("\nCombined removal simulation")
        lines.extend("  - " + n for n in scenario["removed_elements"])
        for edge in scenario["removed_roles"]:
            lines.append(f"  - {edge['from']} -> {edge['to']} [{'/'.join(edge['roles'])}]")
        before, after = scenario["before"], scenario["after"]
        lines.append(f"  Jobs   {before['count']} -> {after['count']}")
        lines.append("  Cold work avoided   " + _cost(scenario["avoided"]))
        lines.extend("    - " + n for n in scenario["avoided"]["elements"])
        for field, title in (("critical_path", "Critical path"), ("scheduled", f"With {scenario['jobs']} workers")):
            if field == "scheduled" and not scenario["jobs"]:
                continue
            key = field + "_seconds"
            saved = scenario[field + "_saved_seconds"]
            change = "" if saved is None else f" ({abs(saved):g}s {'saved' if saved >= 0 else 'longer'})"
            lines.append(f"  {title}   {_seconds(before[key])} -> {_seconds(after[key])}{change}")
        if "rebuild_avoided" in scenario:
            lines.append("  Rebuild work avoided   " + _cost(scenario["rebuild_avoided"]))
            lines.extend("    - " + n for n in scenario["rebuild_avoided"]["elements"])
    lines.append("\nReview dependency configuration and functionality before editing. Independent savings overlap.")
    return "\n".join(lines)


def render_series(report):
    summary = report["summary"]
    span = report["span_days"]
    period = f" over {span} days" if span is not None else ""
    lines = [
        "Targets   " + ", ".join(report["targets"]),
        f"{summary['transitions']} transitions{period}   {report['baseline']} -> {report['intervals'][-1]['snapshot']}",
        "Changed strict keys   " + _cost(summary),
        "Excluded observations   "
        + " · ".join(
            f"{sum(row[field] for row in report['intervals'])} {field}" for field in ("added", "removed", "unresolved")
        ),
        f"\nIf a dependency key stays stable ({summary['changed_dependencies']} changed dependencies)",
    ]
    if "compatibility" in report:
        lines.insert(1, describe_context(report["compatibility"]))
    for row in report["rebuilds"]:
        suffix = "" if row["current"] else " (historical)"
        lines.append(f"  {row['element']}{suffix}   {row['changes']}/{row['comparable']} changes   {_cost(row)}")
    lines.append(f"\nConsumer work avoidable by removing a build role ({summary['build_roles']} candidates)")
    for row in report["build_roles"]:
        suffix = "" if row["current"] else " (historical)"
        lines.append(f"  {row['from']} -> {row['to']}{suffix}   {row['intervals']} intervals   {_cost(row)}")
    if "explain" in report:
        lines.append("\nChanges to " + report["explain"])
        for row in report["intervals"]:
            if "explanation" in row:
                detail = row["explanation"]
                lines.append(f"  {row['snapshot']}   {_cost(detail)}   " + ", ".join(detail["elements"]))
                if detail["missing"]:
                    lines.append("    No history   " + ", ".join(detail["missing"]))
    if "scenario" in report:
        lines.append("\nCombined removal estimate   " + _cost(report["scenario"]["avoided"]))
        for row in report["intervals"]:
            if row["avoided"]["count"]:
                lines.append(f"  {row['snapshot']}   " + ", ".join(row["avoided"]["elements"]))
    if not report["details_complete"]:
        lines.append("Some snapshots lack --details. Independent input changes may be hidden.")
    lines.append(
        "Changed keys estimate serial work. Actual builds can differ. Candidates overlap. Review before editing."
    )
    return "\n".join(lines)

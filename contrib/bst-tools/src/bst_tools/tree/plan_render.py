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
"""Text output shared by planning, impact and rebuild commands."""

from .build_log import ISSUES, LABELS, describe_success
from .context import describe_context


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
    if "compatibility" in result:
        lines.insert(1, describe_context(result["compatibility"]))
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


def render_actual(actual):
    clean = sum(not actual["elements"][name]["issues"] for name in actual["matched"])
    lines = [f"Observed build ({actual['session']})   {clean} as planned"]
    if not actual["plan_complete"]:
        lines.append("The prediction was incomplete. Some jobs could not be classified in advance.")
    if actual["elapsed_seconds"] is not None:
        lines.append(f"Session elapsed   {actual['elapsed_seconds']:g}s")
    for group, label in LABELS.items():
        if group != "matched":
            lines.extend(f"  {label:<18} {name}" for name in actual[group])
    for name, row in actual["elements"].items():
        for issue in row["issues"]:
            if issue != "mismatch":  # Already listed in the key_mismatch group.
                lines.append(f"  {ISSUES[issue]:<18} {name}")
        if row["issues"]:
            lines.extend("    " + describe_success(job) for job in row["successes"])
    if actual["session"] != "success":
        lines.append("Incomplete build evidence. Missing jobs cannot be inferred as skipped.")
    return "\n".join(lines)


def render_timing(report):
    lines = [describe_context(report["compatibility"])]
    for run in report["runs"]:
        lines.append(
            f"Run #{run['run']} · {run['log']} · {run['session']} · {run['builds']} builds, {run['pulls']} pulls"
        )
        if run["elapsed_seconds"] is not None:
            lines.append(f"  Session {run['elapsed_seconds']}s · successful pull work {run['pull_job_seconds']}s")
        lines.append("  " + describe_context(run["compatibility"]))
        if run["compatibility"]["status"] == "conflicting":
            lines.append("  Prediction withheld. Starting new timing history for this inventory.")
        elif run["predicted"]:
            lines.append(
                f"  Predicted critical path {run['predicted']['seconds']}s · " + " -> ".join(run["predicted"]["path"])
            )
        else:
            lines.append(f"  Prediction unavailable · {len(run['missing_history'])} missing timings or incomplete plan")
        observed = run["observed"]
        if observed is None:
            lines.extend(f"  Incomplete: {issue}" for issue in run["issues"])
            continue
        if observed["resolution_seconds"] == 1:
            lines.append("  Whole-second log: job durations are truncated. Use elapsed-us for precise timing.")
        lines.append(f"  Observed job critical path {observed['seconds']}s · " + " -> ".join(observed["path"]))
        if run["prediction_error_seconds"] is not None:
            lines.append(f"  Observed minus predicted {run['prediction_error_seconds']:+}s")
        timeline_info = run["timeline"]
        if timeline_info is None:
            lines.append("  Wall intervals unknown: " + run["timeline_unavailable"])
        else:
            lines.append(
                f"  Build only {timeline_info['build_only_seconds']}s · pull only {timeline_info['pull_only_seconds']}s"
                f" · overlap {timeline_info['overlap_seconds']}s · unknown {timeline_info['unknown_seconds']}s"
            )
            if timeline_info["at_capacity_seconds"] is not None:
                lines.append(
                    f"  Peak builders {timeline_info['peak_builders']}/{report['jobs']}"
                    f" · full capacity {timeline_info['at_capacity_seconds']}s"
                    f" · unused builder slots {timeline_info['unused_slot_seconds']} slot-seconds"
                )
            waits = [i for i in timeline_info["elements"].items() if i[1]["action"] == "build"]
            for name, job in sorted(waits, key=lambda x: -x[1]["ready_wait_seconds"])[:10]:
                busy = job["at_capacity_seconds"]
                capacity = "unknown" if busy is None else f"{busy}s"
                lines.append(
                    f"    {name} · dependencies ready at {job['dependency_ready_seconds']}s"
                    f" · ready wait {job['ready_wait_seconds']}s · at capacity {capacity}"
                    f" · unexplained {job['unknown_wait_seconds']}s"
                )
        if observed["ranking"]:
            lines.append("  Single-job critical path savings · upper bounds, not additive")
            for row in observed["ranking"][:10]:
                lines.append(f"    {row['potential_seconds']}s · {row['action']} {row['element']}")
        rerun = run["rerun"]
        if rerun:
            lines.append(
                f"  Saved vs #{rerun['previous_run']} · critical path {rerun['critical_path_seconds_saved']:+}s"
                f" · session {rerun['elapsed_seconds_saved']:+}s"
            )
            for entry in rerun["recommendations"][:10]:
                lines.append(
                    f"    {entry['element']} · job {entry['job_seconds_saved']:+}s"
                    f" · isolated path effect {entry['isolated_path_seconds_saved']:+}s"
                )
    return "\n".join(lines)

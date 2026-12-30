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
"""Advisory lint evidence from matched build attempts on each revision."""

from . import syscall_coverage
from .context import require_context
from .traversal import walk
from .usage_review import collect_attempts

RULE = "unused-build-dependency"


def _side(graph, traces, consumers):
    attempts, runs = collect_attempts(graph, traces, consumers=consumers)
    for rows in attempts.values():
        for row in rows:
            decision = row["compatibility"]
            if decision["status"] == "conflicting":
                # Preserve lint's existing invalid-input exit for a known conflict.
                raise ValueError(f"Trace {row['run_id']} incompatible with snapshot: " + ", ".join(decision["reasons"]))
    return attempts, runs


def _coverage(rows, runs):
    if {row["run_id"] for row in rows} != runs:
        return "missing-attempt"
    for row in rows:
        if row["exit_code"] or row["status"] != "success":
            return "unsuccessful-build" if row["status"] == "success" else row["status"]
        if reason := syscall_coverage.blocker(row):
            return reason
        if row["coverage"] != "partial" or row["gaps"]:
            return "insufficient-coverage"
    return None


def _signature(rows):
    # Revisions may change keys, commands and run IDs. Compare observation
    # opportunities, preserving multiplicity without depending on job order.
    return sorted(
        (row["targets"], row["observer"], row["action_count"], row.get("syscall_coverage", {}).get("format_version", 0))
        for row in rows
    )


def _statuses(rows):
    statuses = {}
    if rows:
        for provider in rows[0]["providers"]:
            observed = {row["providers"][provider] for row in rows}
            if "unknown" in observed:
                statuses[provider] = "unknown"
            elif observed == {"unobserved"}:
                statuses[provider] = "unobserved"
            else:
                statuses[provider] = "observed" if "observed" in observed else "via-runtime"
    return statuses


def evaluate(graph, baseline, roots, traces, baseline_traces):
    """Withhold both sides of uncertain comparisons, including apparent fixes."""
    if baseline is not None:
        require_context(baseline.metadata, graph.metadata)
        old_plugins = baseline.metadata.get("plugins_sha256")
        new_plugins = graph.metadata.get("plugins_sha256")
        if old_plugins and new_plugins and old_plugins != new_plugins:
            raise ValueError("Incompatible build context: plugins-mismatch")
    consumers = set()
    for side in (graph, baseline):
        if side is not None:
            adjacency = side.adjacency()
            consumers.update(
                name for name, _ in walk(adjacency, roots) if any("build" in roles for _, roles in adjacency[name])
            )
    current, runs = _side(graph, traces, consumers & graph.nodes.keys())
    previous, base_runs = {}, set()
    if baseline is not None:
        previous, base_runs = _side(baseline, baseline_traces, consumers & baseline.nodes.keys())

    before, after, evidence = {}, {}, []
    for name in sorted(consumers):
        new = current.get(name, [])
        old = previous.get(name, [])
        gaps = []
        for label, rows, ids in (("current", new, runs), ("baseline", old, base_runs)):
            missing = {reason for row in rows for reason in row["compatibility"]["reasons"]}
            gaps.extend(f"{label}-{reason}" for reason in sorted(missing))
            if ids and (reason := _coverage(rows, ids)):
                gaps.append(f"{label}-{reason}")
        if baseline is not None and not gaps and _signature(old) != _signature(new):
            gaps.append("coverage-changed")

        left, right = _statuses(old), _statuses(new)
        unknown = {n for n in left.keys() | right.keys() if "unknown" in (left.get(n), right.get(n))}
        if not gaps:
            for selected, statuses in ((before, left), (after, right)):
                selected[name] = sorted(n for n, s in statuses.items() if s == "unobserved" and n not in unknown)
        evidence.append(
            {
                "consumer": name,
                "current": new,
                "baseline": old,
                "skipped": gaps,
                "unknown_providers": sorted(unknown),
            }
        )
    return before, after, evidence

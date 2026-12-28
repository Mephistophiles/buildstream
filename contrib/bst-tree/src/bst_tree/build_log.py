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
"""Read one BuildStream main log and compare scheduler outcomes with a pre-build plan."""

import re
import sys
from contextlib import nullcontext
from pathlib import Path

from .model import read_snapshot, same_value

# The default format uses elapsed (whole seconds). Also accept elapsed-us.
# Nested plugin activities can say SUCCESS too. Only the scheduler prints
# the per-job log filename in the message column.
_LINE = re.compile(
    r"^(?:\[((?:[01]\d|2[0-3])):([0-5]\d):([0-5]\d)\.(\d{6})\])?"
    r"\[(?:(\d+):([0-5]\d):([0-5]\d)(\.\d{6})?|--:--:--(?:\.------)?)\]"
    r"\[([^\]]*)\]\[\s*(build|pull|main):(.+?)\s*\]\s+"
    r"(START|SUCCESS|FAIL|BUG|SKIPPED|WARN)\s+(.*)$"
)


def events(lines):
    for line in lines:
        match = _LINE.match(line)
        if not match:
            continue
        h, m, s, us, hours, minutes, seconds, fraction, key, kind, name, status, message = match.groups()
        message = message.strip()
        if kind == "main":
            if name != "core activity" or message not in ("Build", "Build Terminated"):
                continue
        elif (
            not name.endswith(".bst")
            or status == "WARN"
            or status in ("START", "SUCCESS")
            and not re.search(rf"-{kind}\.[^/]+\.log$", message)
        ):
            continue
        if status == "SUCCESS" and hours is None:
            continue
        event = {
            "element": name,
            "action": kind,
            "status": status,
            "key": key.strip(),
            "seconds": None
            if hours is None
            else int(hours) * 3600 + int(minutes) * 60 + int(seconds) + float(fraction or 0),
            "resolution_seconds": 0.000001 if fraction else 1,
        }
        if h is not None:
            event["wallclock_us"] = (int(h) * 3600 + int(m) * 60 + int(s)) * 1_000_000 + int(us)
        yield event


def read_log(path):
    jobs = {}
    started = None
    end = None
    with nullcontext(sys.stdin) if path == "-" else open(path, encoding="utf-8") as lines:
        for event in events(lines):
            if end is not None:
                # A failed session can repeat individual diagnostics in its summary.
                if end["status"] != "SUCCESS" and event["action"] != "main" and event["status"] in ("FAIL", "BUG"):
                    continue
                raise ValueError("Expected one build session per log, found events after the session ended")
            if event["action"] == "main":
                if event["status"] == "START":
                    if started or jobs:
                        raise ValueError("Expected one build session per log")
                    started = event
                else:
                    end = event
            else:
                jobs.setdefault(event["element"], []).append(event)
    if not (jobs or started or end):
        raise ValueError("No BuildStream build session or scheduler jobs recognized in the main log")
    complete = bool(started and end and end["status"] == "SUCCESS")
    return {
        "session": "success" if complete else "failed" if end and end["status"] != "SUCCESS" else "partial",
        "elapsed_seconds": end["seconds"] if end else None,
        "jobs": jobs,
        "start_us": started.get("wallclock_us") if started else None,
        "end_us": end.get("wallclock_us") if end else None,
    }


def paired_runs(pairs, *, level="graph"):
    """Load strict snapshot/log pairs once, rejecting reused logs and incompatible project options."""
    previous = None
    seen_logs = set()
    for snapshot, path in pairs:
        if path != "-":
            info = Path(path).stat()
            identity = info.st_dev, info.st_ino
        else:
            identity = "-"
        if identity in seen_logs:
            raise ValueError(f"Duplicate input log: {path}")
        seen_logs.add(identity)
        try:
            graph = read_snapshot(snapshot, level=level)
            if graph.metadata.get("strict") is not True:
                raise ValueError("Strict snapshot required")
            current = {k: graph.metadata.get(k) for k in ("bst_version", "options")}
            if previous is not None and not same_value(previous, current):
                raise ValueError("BuildStream version or project options differ")
            log = read_log(path)
        except (ValueError, OSError) as exc:
            raise ValueError(f"{snapshot} / {path}: {exc}") from exc
        yield snapshot, path, graph, log
        previous = current


LABELS = {
    "unexpected": "Unexpected build",
    "key_mismatch": "Different key",
    "failed": "Failed",
    "pulled": "Pulled",
    "skipped": "Skipped",
    "unobserved": "Unobserved",
    "matched": "As planned",
}


def compare_log(report, log):
    """Match exact names. Successful builds take precedence over prior pulls and retries."""
    expected = set(report["build"])
    groups = {key: [] for key in LABELS}
    rows = {}
    for name in sorted(expected | log["jobs"].keys()):
        history = log["jobs"].get(name, [])
        builds = [e for e in history if e["action"] == "build"]
        pulls = [e for e in history if e["action"] == "pull" and e["status"] == "SUCCESS"]
        successful = [e for e in builds if e["status"] == "SUCCESS"]
        prediction = report["elements"].get(name, {})
        key = prediction.get("key")
        if successful:
            outcome = "matched" if name in expected else "unexpected"
            event = successful[-1]
        elif builds and builds[-1]["status"] in ("FAIL", "BUG"):
            outcome, event = "failed", builds[-1]
        elif pulls:
            outcome, event = "pulled", pulls[-1]
        elif builds and builds[-1]["status"] == "SKIPPED":
            outcome, event = "skipped", builds[-1]
        elif name in expected:
            outcome = "skipped" if log["session"] == "success" and not builds else "unobserved"
            event = builds[-1] if builds else None
        else:
            # A pull miss or a started job alone is not evidence of a rebuild.
            continue
        brief = event["key"] if event else ""
        mismatch = bool(key and re.fullmatch("[a-f0-9]+", brief) and not key.startswith(brief))
        if mismatch and outcome == "matched":
            outcome = "key_mismatch"
        elif mismatch:
            groups["key_mismatch"].append(name)
        groups[outcome].append(name)
        rows[name] = {
            "outcome": outcome,
            "predicted": prediction.get("action", "not required"),
            "key_mismatch": mismatch,
            "observed_key": brief or None,
            "build_count": len(successful),
            "build_seconds": sum(e["seconds"] for e in successful) if successful else None,
            "pull_count": len(pulls),
            "pull_seconds": sum(e["seconds"] for e in pulls) if pulls else None,
            "last_status": event["status"] if event else None,
        }
    consistent = (
        report["complete"]
        and log["session"] == "success"
        and not any(names for group, names in groups.items() if group != "matched")
        and all(row["build_count"] == 1 for row in rows.values())
    )
    return {
        "session": log["session"],
        "plan_complete": report["complete"],
        "elapsed_seconds": log["elapsed_seconds"],
        "consistent": consistent,
        "elements": rows,
        **groups,
    }


def render_actual(actual):
    lines = [f"Observed build ({actual['session']})   {len(actual['matched'])} as planned"]
    if not actual["plan_complete"]:
        lines.append("The prediction was incomplete. Some jobs could not be classified in advance.")
    if actual["elapsed_seconds"] is not None:
        lines.append(f"Session elapsed   {actual['elapsed_seconds']:g}s")
    for group, label in LABELS.items():
        if group != "matched":
            lines.extend(f"  {label:<18} {name}" for name in actual[group])
    for name, row in actual["elements"].items():
        if row["build_count"] > 1:
            lines.append(f"  Built {row['build_count']} times   {name}")
    if actual["session"] != "success":
        lines.append("Incomplete build evidence. Missing jobs cannot be inferred as skipped.")
    return "\n".join(lines)

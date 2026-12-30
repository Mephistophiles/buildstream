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

import os
import re
import sys
from bisect import bisect_left
from contextlib import nullcontext
from pathlib import Path

from .context import key_evidence
from .model import read_snapshot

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


def check_logs(paths):
    """Reject repeated input identities before consuming any stream."""
    seen = set()
    for path in paths:
        if path == "-":
            try:
                info = os.fstat(sys.stdin.fileno())
            except (AttributeError, OSError, ValueError):
                info = None
        else:
            info = Path(path).stat()
        identity = (info.st_dev, info.st_ino) if info else "-"
        if identity in seen:
            raise ValueError(f"Duplicate input log: {path}")
        seen.add(identity)


def paired_runs(pairs, series, *, level="graph"):
    """Load strict snapshot/log pairs once, rejecting reused logs and incompatible project options."""
    check_logs(path for _, path in pairs)
    for snapshot, path in pairs:
        try:
            graph = read_snapshot(snapshot, level=level)
            series.snapshot(graph.metadata)
            log = read_log(path)
        except (ValueError, OSError) as exc:
            raise ValueError(f"{snapshot} / {path}: {exc}") from exc
        yield snapshot, path, graph, log


def successful_jobs(events):
    """Yield every completed scheduler job and the pull preceding a local build."""
    pulls = {}
    for event in events:
        action, name = event["action"], event["element"]
        if action == "pull":
            pulls[name] = event["status"]
        if action != "main" and event["status"] == "SUCCESS":
            yield event, pulls.get(name) if action == "build" else None


def job_record(event, nodes):
    name = event["element"]
    return {
        "element": name,
        "action": event["action"],
        "key": nodes.get(name, {}).get("key"),
        "logged_key": event["key"],
        "seconds": event["seconds"],
        "resolution_seconds": event["resolution_seconds"],
    }


def full_key(key):
    return bool(key and re.fullmatch("[0-9a-f]{64}", key))


def collect_keys(keys, nodes, jobs):
    """Include even unbuilt snapshot keys in the series-wide collision check."""
    for name, node in nodes.items():
        if full_key(node["key"]):
            keys[name].add(node["key"])
    for job in jobs:
        if full_key(job["logged_key"]):
            keys[job["element"]].add(job["logged_key"])


def job_evidence(expected, logged, candidates=(), *, legacy=False):
    """Candidates are sorted distinct full keys for this element, including the expected key."""
    if legacy and expected is None:
        return "name_only"
    evidence = key_evidence(expected, logged)
    if legacy and expected and re.fullmatch("[0-9a-f]{1,63}", expected) and re.fullmatch("[0-9a-f]{1,64}", logged):
        evidence = "prefix" if expected.startswith(logged) else "mismatch"
    if evidence == "prefix":
        second = bisect_left(candidates, logged) + 1
        if second < len(candidates) and candidates[second].startswith(logged):
            return "ambiguous"
    return evidence


ISSUES = {
    "mismatch": "Key mismatch",
    "missing": "Missing key",
    "ambiguous": "Ambiguous key prefix",
    "multiple": "Multiple successful jobs",
}


def describe_success(job):
    return f"{job['action']} · {job['logged_key'] or '—'} · {job['evidence']}"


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
    """Check all successes. Prefer the last build only for the displayed outcome."""
    expected = set(report["build"])
    groups = {key: [] for key in LABELS}
    rows = {}
    for name in sorted(expected | log["jobs"].keys()):
        history = log["jobs"].get(name, [])
        builds = [e for e in history if e["action"] == "build"]
        completed = [event for event, _ in successful_jobs(history)]
        prediction = report["elements"].get(name, {})
        key = prediction.get("key")
        candidates = sorted({k for k in [key, *(e["key"] for e in completed)] if full_key(k)})
        successes = []
        for job in completed:
            evidence = job_evidence(key, job["key"], candidates, legacy=True)
            if evidence == "prefix" and (name, job["key"]) in log.get("ambiguous", ()):
                evidence = "ambiguous"
            successes.append({"action": job["action"], "logged_key": job["key"], "evidence": evidence})
        issues = {job["evidence"] for job in successes if job["evidence"] in ISSUES}
        if len(completed) > 1:
            issues.add("multiple")
        pulls = [e for e in completed if e["action"] == "pull"]
        successful = [e for e in completed if e["action"] == "build"]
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
        mismatch = "mismatch" in issues
        if mismatch and outcome == "matched":
            outcome = "key_mismatch"
        elif mismatch:
            groups["key_mismatch"].append(name)
        groups[outcome].append(name)
        rows[name] = {
            "outcome": outcome,
            "successes": successes,
            "issues": sorted(issues),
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
        and not any(row["issues"] for row in rows.values())
    )
    return {
        "session": log["session"],
        "plan_complete": report["complete"],
        "elapsed_seconds": log["elapsed_seconds"],
        "consistent": consistent,
        "elements": rows,
        **groups,
    }

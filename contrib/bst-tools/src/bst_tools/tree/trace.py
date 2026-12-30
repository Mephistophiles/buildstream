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
"""Bounded JSON Lines build traces and offline reports. No BuildStream imports."""

import json
import re
import threading
from collections import Counter
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from bst_tools.core.json_input import Budget
from bst_tools.core.json_input import records as json_records
from bst_tools.core.ownership import Owner, PathOwners

from . import plugin_profile, syscall_coverage
from .trace_context import validate_context

LIVE_BST_VERSION = plugin_profile.LIVE_BST_VERSION
FILE_OPERATIONS = ("read", "pread64", "access", "faccessat", "newfstatat", "statx")
DEFAULT_LIMIT = 64 * 1024 * 1024
RECORD_LIMIT = 64 * 1024
RESERVE = 512  # Worker statistics and the parent process exit status.


PREFLIGHT_ERRORS = {
    "ptrace": "The disposable tracer reported a permission failure. Check worker tracing policy (Yama, AppArmor, seccomp).",
    "privileged": "The probe shell or its child had CAP_SYS_PTRACE. Use an unprivileged build sandbox.",
    "timeout": "The disposable tracer test timed out. Check local BuildBox startup.",
    "unverified": "Could not verify a safe file read. Check the local runner, tracer and sandbox permissions.",
}


def preflight_error(report):
    check = report.get("preflight")
    if not check or check["result"] not in PREFLIGHT_ERRORS:
        return None
    scope = check["scope"] if check["scope"] is not None else "unknown"
    return (
        f"Trace preflight blocked (Yama ptrace_scope={scope}). {PREFLIGHT_ERRORS[check['result']]} "
        "No project build was scheduled. Coverage unknown. Run bst-doctor --probe or build without syscall tracing."
    )


def encode(row):
    return json.dumps(row, separators=(",", ":"), allow_nan=False).encode() + b"\n"


def sandbox_path(path):
    if not isinstance(path, str) or not path.startswith("/") or "\0" in path or ".." in path.split("/"):
        raise ValueError("Invalid sandbox path")
    return str(PurePosixPath("/" + path.lstrip("/")))


class Journal:
    """Serialize concurrent job events, preserving space for a loss counter."""

    def __init__(self, stream, remaining):
        self.stream = stream
        self.remaining = remaining
        self.lock = threading.Lock()
        self.dropped = 0
        self.preflight = None

    def emit(self, kind, attempt, **fields):
        line = encode(dict(kind=kind, attempt=attempt, **fields))
        with self.lock:
            if self.dropped or len(line) > min(RECORD_LIMIT, self.remaining):
                # Stop at a valid prefix. Never invent an owner from a partial stage.
                self.dropped += 1
                return False
            try:
                written = self.stream.write(line)
            except OSError:
                written = 0
            if written != len(line):
                # Keep draining the FIFO even when the filesystem is full.
                self.dropped += 1
                return False
            self.remaining -= len(line)
            return True

    def finish(self):
        with self.lock:
            stats = {"kind": "stats", "dropped": self.dropped}
            if self.preflight is not None:
                stats["preflight"] = self.preflight
            self.stream.write(encode(stats))


def records(stream, limit, batch=None):
    journal = Budget(limit)
    # The smaller allowance bounds every readline, including the EOF probe.
    # When the batch binds first, charge it directly even at zero remaining.
    shared = batch is not None and batch.remaining < journal.remaining
    for number, row in json_records(
        stream,
        budget=batch if shared else journal,
        limit=RECORD_LIMIT,
        label="Trace",
        budget_label="--max-total-bytes" if shared else "--max-bytes",
    ):
        if not isinstance(row, dict) or not isinstance(row.get("kind"), str) or not row["kind"]:
            raise ValueError(f"Malformed trace line {number}")
        yield row
    if batch is not None and not shared:
        batch.charge(limit - journal.remaining)


def _text(value):
    if not isinstance(value, str) or not value or not value.isprintable():
        raise ValueError("Expected non-empty trace text")
    return value


def _number(value):
    if type(value) is not int or value < 0:
        raise ValueError("Expected a nonnegative trace integer")
    return value


def _choice(value, choices):
    if value not in choices:
        raise ValueError("Unknown trace event value")
    return value


def _check_snapshot(graph, item):
    if graph is None:
        return
    name = item["element"]
    if name not in graph.nodes or not item["key"] or item["key"] != graph.nodes[name]["key"]:
        raise ValueError(f"Snapshot missing or mismatched key for {name}")
    if graph.metadata.get("strict") is not True:
        raise ValueError("Use a strict snapshot for replay")


def _attempt(row, summary):
    key = row.get("key")
    if key is not None and not re.fullmatch("[0-9a-f]{64}", _text(key)):
        raise ValueError("Invalid trace key")
    status = _choice(row.get("status"), ("started", "cached", "pulled"))
    return {
        "attempt": _number(row.get("attempt")),
        "element": _text(row.get("element")),
        "key": key,
        "status": status,
        "digest": _text(row["digest"]) if row.get("digest") is not None else None,
        "unresolved": 0,
        "coverage": "unknown",
        "staged": Counter(),
        "gaps": set() if status == "started" else {status},
        "action_count": 0,
        "syscall_actions": 0,
        **({} if summary else {"requests": [], "actions": [], "inputs": []}),
    }


@dataclass(slots=True)
class _Active:
    """Validation state lives until finish, even for attempts without an output row."""

    item: dict | None
    owners: PathOwners = field(default_factory=PathOwners)
    detailed: bool = False
    action: int = 0
    mode: str | None = None
    ambiguous_paths: dict[str, int] = field(default_factory=dict)

    def publish_candidates(self):
        # Keep one ordered list per path, even for many observations. Each
        # event refers only to the prefix visible at that point in replay.
        if self.ambiguous_paths:
            self.item["owner_candidates"] = {
                path: [
                    {"provider": owner.element, "artifact": owner.artifact}
                    for owner in self.owners.candidates(path)[:count]
                ]
                for path, count in self.ambiguous_paths.items()
            }


def _update(state, row, graph, on_stage, keep_input, on_action):
    item = state.item
    kind = row["kind"]
    if kind == "stage":
        provider = _text(row.get("provider"))
        artifact = _text(row.get("artifact"))
        if item is not None and graph is not None:
            _check_snapshot(graph, {"element": provider, "key": artifact.rsplit("/", 1)[-1]})
        paths = row.get("paths")
        if not isinstance(paths, list):
            raise ValueError("Invalid stage paths")
        if item is not None:
            item["staged"][provider] += len(paths)
        candidate = Owner(provider, artifact)
        for path in paths:
            path = sandbox_path(path)
            first = state.owners.add(path, candidate)
            if item is not None and on_stage is not None:
                on_stage(item, path, candidate, first)
    elif kind == "request":
        executable = _text(row.get("executable"))
        integration = _text(row["integration"]) if row.get("integration") is not None else None
        if item is not None:
            if "requests" in item:
                item["requests"].append(executable)
                if integration is not None:
                    item.setdefault("integrations", []).append(integration)
            elif integration is not None:
                item.setdefault("integrations", set()).add(integration)
    elif kind == "action":
        action = _number(row.get("action"))
        if action != state.action + 1:
            raise ValueError("Unexpected trace action sequence")
        mode = _choice(row.get("mode"), ("hooks", "syscalls", "remote", "unavailable"))
        record = {"action": action, "mode": mode, "command_digest": _text(row.get("command_digest"))}
        if "tracer" in row:
            if mode != "syscalls":
                raise ValueError("Tracer without local syscall action")
            record["tracer"] = _choice(row["tracer"], ("host", "sandbox", "bundled"))
        state.action, state.mode = action, mode
        if item is not None:
            if on_action is not None:
                on_action(item, record)
            item["action_count"] = action
            if "actions" in item:
                item["actions"].append(record)
            if mode == "syscalls":
                item["syscall_actions"] += 1
            else:
                item["gaps"].add(mode)
    elif kind == "input":
        action = _number(row.get("action"))
        if not action or action != state.action or state.mode != "syscalls":
            raise ValueError("Observation without matching local trace action")
        path = sandbox_path(row.get("path"))
        try:
            owner = state.owners.unique(path)
        except KeyError:
            raise ValueError("Observation without a stage record") from None
        operation = _choice(row.get("operation"), ("execve", "openat", *FILE_OPERATIONS))
        if item is not None:
            item["coverage"] = "partial"
            provider, artifact = (owner.element, owner.artifact) if owner else (None, None)
            event = {
                "action": action,
                "operation": operation,
                "path": path,
                "provider": provider,
                "artifact": artifact,
            }
            # Update usage even when the caller needs no individual witnesses.
            keep = keep_input is None or keep_input(item, event)
            if keep and "inputs" in item:
                if owner is None:
                    count = state.owners.candidate_count(path)
                    event["candidate_count"] = count
                    state.ambiguous_paths[path] = count
                events = item.setdefault("file_events", []) if operation in FILE_OPERATIONS else item["inputs"]
                events.append(event)
    elif kind == "syscall-summary":
        action = _number(row.get("action"))
        if not state.detailed or state.mode != "syscalls" or action != state.action:
            raise ValueError("Unexpected syscall summary")
        if row.keys() != {"kind", "attempt", "action", "counts"}:
            raise ValueError("Unexpected syscall summary fields")
        unresolved = syscall_coverage.validate_counts(row["counts"])
        state.mode = None  # Disallow a second summary or a witness after the summary.
        if item is not None:
            item["syscall_coverage"]["actions"].append({"action": action, "counts": row["counts"]})
            item["unresolved"] += unresolved
            if unresolved:
                item["gaps"].add("unresolved-syscalls")
    elif kind == "gap":
        reason = _text(row.get("reason"))
        count = 0
        if reason == "unresolved-syscalls":
            if state.detailed:
                raise ValueError("Aggregate syscall count in a classified journal")
            count = _number(row.get("count"))
            if not count:
                return
        if item is not None:
            item["gaps"].add(reason)
            item["unresolved"] += count
    elif kind == "finish":
        status = _choice(row.get("status"), ("success", "failed"))
        digest = _text(row["digest"]) if row.get("digest") is not None else None
        if item is not None:
            item["status"] = status
            if digest is not None:
                item["digest"] = digest
    else:
        raise ValueError(f"Unknown trace event {kind!r}")


def replay(
    stream,
    *,
    limit=DEFAULT_LIMIT,
    batch=None,
    element=None,
    graph=None,
    on_stage=None,
    elements=None,
    keep_input=None,
    summary=False,
    on_action=None,
):
    """Validate through the footer. Summary callbacks see the same stages, actions and attributed inputs."""
    rows = records(stream, limit, batch)
    header = next(rows, {})
    if header.get("kind") != "run" or _number(header.get("format_version")) != 1:
        raise ValueError("Expected bst-trace run format_version 1")
    if "context" in header:
        validate_context(header["context"])
    run_id = _text(header.get("run_id"))
    version = _text(header.get("bst_version"))
    observer = _choice(header.get("observer", "legacy"), ("legacy", "basic", "file-access"))
    targets = header.get("targets")
    if not isinstance(targets, list) or not targets:
        raise ValueError("Missing trace targets")
    targets = [_text(target) for target in targets]
    detailed = "syscall_coverage_version" in header
    if detailed and _number(header["syscall_coverage_version"]) != syscall_coverage.VERSION:
        raise ValueError("Unsupported syscall coverage version")
    seen = set()
    active = {}
    selected = []
    dropped = exit_code = preflight = None
    for row in rows:
        kind = row["kind"]
        if exit_code is not None or (dropped is not None and kind != "end"):
            raise ValueError("Unexpected events after trace footer")
        if kind == "stats":
            dropped = _number(row.get("dropped"))
            if "preflight" in row:
                preflight = row["preflight"]
                if not isinstance(preflight, dict) or set(preflight) != {"result", "scope"}:
                    raise ValueError("Invalid trace preflight")
                _choice(preflight["result"], ("host", "bundled", *PREFLIGHT_ERRORS))
                if preflight["scope"] is not None:
                    _choice(_number(preflight["scope"]), range(4))
        elif kind == "end":
            exit_code = _number(row.get("exit_code"))
        else:
            if kind == "input" and row.get("operation") in FILE_OPERATIONS and observer != "file-access":
                raise ValueError("File evidence requires the file-access observer")
            index = _number(row.get("attempt"))
            if kind == "attempt":
                if index in seen:
                    raise ValueError("Duplicate trace attempt")
                seen.add(index)
                item = _attempt(row, summary)
                name = item["element"]
                matches = (not element or name == element) and (elements is None or name in elements)
                if matches:
                    _check_snapshot(graph, item)
                    if detailed:
                        item["syscall_coverage"] = {"format_version": syscall_coverage.VERSION, "actions": []}
                    selected.append(item)
                if item["status"] == "started":
                    active[index] = _Active(item if matches else None, detailed=detailed)
            elif index not in seen:
                raise ValueError("Trace event without attempt")
            elif index not in active:
                raise ValueError("Event after closed trace attempt")
            else:
                _update(active[index], row, graph, on_stage, keep_input, on_action)
                if kind == "finish":
                    active.pop(index).publish_candidates()
    if exit_code is None or (exit_code == 0 and dropped is None):
        raise ValueError("Incomplete trace, missing build exit status or statistics")
    if preflight and preflight["result"] in PREFLIGHT_ERRORS and (seen or not exit_code):
        raise ValueError("Blocked trace preflight conflicts with recorded build")
    for state in active.values():
        state.publish_candidates()
    for item in selected:
        if item["status"] == "started":
            item["status"] = "unfinished"
        if item["status"] in ("failed", "unfinished"):
            item["gaps"].add(item["status"])
        if dropped is None or dropped:
            item["gaps"].add("event-loss")
        expected = item.pop("syscall_actions")
        if detailed and len(item["syscall_coverage"]["actions"]) != expected:
            item["gaps"].add("missing-syscall-summary")
        if not item["action_count"] and item["status"] == "success":
            item["gaps"].add("no-actions")
        item["gaps"] = sorted(item["gaps"])
        if not summary:
            del item["action_count"]
    if element and not selected:
        raise ValueError(f"No recorded attempt for {element}")
    return {
        # Only the full projection is a portable trace report.
        **({} if summary else {"format_version": 1, "query": "trace"}),
        **({"context": header["context"]} if "context" in header else {}),
        **({"preflight": preflight} if preflight else {}),
        "observer": observer,
        "run_id": run_id,
        "bst_version": version,
        "targets": targets,
        "exit_code": exit_code,
        "dropped": dropped,
        "attempts": selected,
    }


def render(report):
    if error := preflight_error(report):
        return error
    dropped = report["dropped"]
    lines = [f"Build exit {report['exit_code']}   dropped events {dropped if dropped is not None else 'unknown'}"]
    if check := report.get("preflight"):
        lines.append(f"Preflight observed a staged read with {check['result']} strace.")
        if any(a.get("tracer") == "sandbox" for row in report["attempts"] for a in row["actions"]):
            lines.append("Project actions used a staged tracer outside the scope of the preflight.")
    for row in report["attempts"]:
        gaps = ", ".join(row["gaps"]) or "selected syscalls only"
        lines.append(
            f"#{row['attempt']} {row['element']}   {row['status']}   {len(row['actions'])} actions"
            f"   coverage {row['coverage']} ({gaps})"
        )
        for source in ("bundled", "host"):
            if any(action.get("tracer") == source for action in row["actions"]):
                lines.append(f"  using {source} strace via temporary mount")
        lines.extend("  " + line for line in syscall_coverage.details(row))
        for provider, count in sorted(row["staged"].items()):
            lines.append(f"  staged  {provider}   {count} paths")
        for provider in sorted(set(row.get("integrations", ()))):
            lines.append(f"  integration command   {provider}")
        for item in row["inputs"] + row.get("file_events", []):
            lines.append(f"  {item['operation']}  {item['path']!r}   {item['provider'] or 'ambiguous provider'}")
    if not report["attempts"]:
        lines.append("No attempts observed. Input usage is unknown.")
    return "\n".join(lines)

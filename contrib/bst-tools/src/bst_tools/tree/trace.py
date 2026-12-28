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
from pathlib import PurePosixPath

from bst_tools.core.json_input import Budget, records as json_records
from bst_tools.core.ownership import Owner, PathOwners

LIVE_BST_VERSION = "2.8.2"
FILE_OPERATIONS = ("read", "pread64", "access", "faccessat", "newfstatat", "statx")
DEFAULT_LIMIT = 64 * 1024 * 1024
RECORD_LIMIT = 64 * 1024
RESERVE = 512  # Worker statistics and the parent process exit status.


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
            self.stream.write(encode({"kind": "stats", "dropped": self.dropped}))


def records(stream, limit):
    for number, row in json_records(stream, budget=Budget(limit), limit=RECORD_LIMIT, label="Trace"):
        if not isinstance(row, dict) or not isinstance(row.get("kind"), str) or not row["kind"]:
            raise ValueError(f"Malformed trace line {number}")
        yield row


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


def _attempt(row):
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
        "requests": [],
        "actions": [],
        "staged": Counter(),
        "inputs": [],
        "gaps": [] if status == "started" else [status],
    }


def _update(item, owners, row, graph=None, on_stage=None):
    kind = row["kind"]
    if item["status"] != "started":
        raise ValueError("Event after closed trace attempt")
    if kind == "stage":
        provider = _text(row.get("provider"))
        artifact = _text(row.get("artifact"))
        if graph is not None:
            _check_snapshot(graph, {"element": provider, "key": artifact.rsplit("/", 1)[-1]})
        paths = row.get("paths")
        if not isinstance(paths, list):
            raise ValueError("Invalid stage paths")
        item["staged"][provider] += len(paths)
        candidate = Owner(provider, artifact)
        for path in paths:
            path = sandbox_path(path)
            first = owners.add(path, candidate)
            if on_stage is not None:
                on_stage(item, path, candidate, first)
    elif kind == "request":
        item["requests"].append(_text(row.get("executable")))
        if row.get("integration") is not None:
            item.setdefault("integrations", []).append(_text(row["integration"]))
    elif kind == "action":
        action = _number(row.get("action"))
        if action != len(item["actions"]) + 1:
            raise ValueError("Unexpected trace action sequence")
        mode = _choice(row.get("mode"), ("hooks", "syscalls", "remote", "unavailable"))
        item["actions"].append({"action": action, "mode": mode, "command_digest": _text(row.get("command_digest"))})
        if "tracer" in row:
            if mode != "syscalls":
                raise ValueError("Tracer without local syscall action")
            item["actions"][-1]["tracer"] = _choice(row["tracer"], ("host", "sandbox", "bundled"))
        if mode != "syscalls":
            item["gaps"].append(mode)
    elif kind == "input":
        action = _number(row.get("action"))
        if not action or action != len(item["actions"]) or item["actions"][-1]["mode"] != "syscalls":
            raise ValueError("Observation without matching local trace action")
        path = sandbox_path(row.get("path"))
        try:
            owner = owners.unique(path)
        except KeyError:
            raise ValueError("Observation without a stage record") from None
        provider, artifact = (owner.element, owner.artifact) if owner else (None, None)
        operation = _choice(row.get("operation"), ("execve", "openat", *FILE_OPERATIONS))
        events = item.setdefault("file_events", []) if operation in FILE_OPERATIONS else item["inputs"]
        events.append(
            {"action": action, "operation": operation, "path": path, "provider": provider, "artifact": artifact}
        )
    elif kind == "gap":
        reason = _text(row.get("reason"))
        item["gaps"].append(reason)
        if reason == "unresolved-syscalls":
            item["unresolved"] += _number(row.get("count"))
    elif kind == "finish":
        item["status"] = _choice(row.get("status"), ("success", "failed"))
        if row.get("digest") is not None:
            item["digest"] = _text(row["digest"])
        owners.clear()
    else:
        raise ValueError(f"Unknown trace event {kind!r}")


def replay(stream, *, limit=DEFAULT_LIMIT, element=None, graph=None, on_stage=None, elements=None):
    def selected_attempt(item):
        name = item["element"]
        return (not element or name == element) and (elements is None or name in elements)

    rows = records(stream, limit)
    header = next(rows, {})
    if header.get("kind") != "run" or _number(header.get("format_version")) != 1:
        raise ValueError("Expected bst-trace run format_version 1")
    run_id = _text(header.get("run_id"))
    version = _text(header.get("bst_version"))
    observer = _choice(header.get("observer", "legacy"), ("legacy", "basic", "file-access"))
    targets = header.get("targets")
    if not isinstance(targets, list) or not targets:
        raise ValueError("Missing trace targets")
    targets = [_text(target) for target in targets]
    attempts = {}
    owners = {}
    dropped = exit_code = None
    for row in rows:
        kind = row["kind"]
        if exit_code is not None or (dropped is not None and kind != "end"):
            raise ValueError("Unexpected events after trace footer")
        if kind == "stats":
            dropped = _number(row.get("dropped"))
        elif kind == "end":
            exit_code = _number(row.get("exit_code"))
        else:
            if kind == "input" and row.get("operation") in FILE_OPERATIONS and observer != "file-access":
                raise ValueError("File evidence requires the file-access observer")
            index = _number(row.get("attempt"))
            if kind == "attempt":
                if index in attempts:
                    raise ValueError("Duplicate trace attempt")
                item = attempts[index] = _attempt(row)
                if selected_attempt(item):
                    _check_snapshot(graph, item)
                owners[index] = PathOwners()
            elif index not in attempts:
                raise ValueError("Trace event without attempt")
            else:
                item = attempts[index]
                matches = selected_attempt(item)
                _update(item, owners[index], row, graph if matches else None, on_stage if matches else None)
    if exit_code is None or (exit_code == 0 and dropped is None):
        raise ValueError("Incomplete trace, missing build exit status or statistics")
    selected = []
    for item in attempts.values():
        if not selected_attempt(item):
            continue
        if item["status"] == "started":
            item["status"] = "unfinished"
        if item["status"] in ("failed", "unfinished"):
            item["gaps"].append(item["status"])
        if dropped is None or dropped:
            item["gaps"].append("event-loss")
        if not item["actions"] and item["status"] == "success":
            item["gaps"].append("no-actions")
        item["coverage"] = "partial" if item["inputs"] or item.get("file_events") else "unknown"
        item["gaps"] = sorted(set(item["gaps"]))
        selected.append(item)
    if element and not selected:
        raise ValueError(f"No recorded attempt for {element}")
    return {
        "format_version": 1,
        "query": "trace",
        "observer": observer,
        "run_id": run_id,
        "bst_version": version,
        "targets": targets,
        "exit_code": exit_code,
        "dropped": dropped,
        "attempts": selected,
    }


def render(report):
    dropped = report["dropped"]
    lines = [f"Build exit {report['exit_code']}   dropped events {dropped if dropped is not None else 'unknown'}"]
    for row in report["attempts"]:
        gaps = ", ".join(row["gaps"]) or "selected syscalls only"
        lines.append(
            f"#{row['attempt']} {row['element']}   {row['status']}   {len(row['actions'])} actions"
            f"   coverage {row['coverage']} ({gaps})"
        )
        for source in ("bundled", "host"):
            if any(action.get("tracer") == source for action in row["actions"]):
                lines.append(f"  using {source} strace via temporary mount")
        if row["unresolved"]:
            lines.append(f"  unresolved syscall lines   {row['unresolved']}")
        for provider, count in sorted(row["staged"].items()):
            lines.append(f"  staged  {provider}   {count} paths")
        for provider in sorted(set(row.get("integrations", ()))):
            lines.append(f"  integration command   {provider}")
        for item in row["inputs"] + row.get("file_events", []):
            lines.append(f"  {item['operation']}  {item['path']!r}   {item['provider'] or 'ambiguous provider'}")
    if not report["attempts"]:
        lines.append("No attempts observed. Input usage is unknown.")
    return "\n".join(lines)

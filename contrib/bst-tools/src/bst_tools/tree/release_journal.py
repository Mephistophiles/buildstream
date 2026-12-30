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
"""Private release evidence for one operation. No journal contents enter the SBOM index."""

import io
from dataclasses import dataclass

from . import trace
from .release_records import require

MAX_BINDINGS = 100_000
MAX_WORK = 1_000_000


@dataclass
class JournalBudget:
    """Independent of the shared document byte allowance. Count cache hits too."""

    bindings: int = 0
    work: int = 0
    unique_bytes: int = 0

    def bind(self):
        self.bindings += 1
        require(self.bindings <= MAX_BINDINGS, "input trace binding limit exceeded")

    def charge(self, count=1):
        self.work += count
        require(self.work <= MAX_WORK, "input trace lookup limit exceeded")


@dataclass(slots=True)
class _File:
    """Preserve the first owner's identity and the first decisive file event."""

    provider: str | None
    artifact: str | None
    read: str | None = None
    ambiguous: bool = False

    def observe(self, event):
        # Staging only adds owners. A later overlap cannot revoke an
        # earlier unique read, or turn an ambiguous event into a unique one.
        if self.read is None and not self.ambiguous:
            if event["provider"] is None:
                self.ambiguous = True
            elif event["operation"] in ("read", "pread64"):
                self.read = event["operation"]


class JournalIndex:
    """Replay once, keeping only the evidence needed by the requested staged paths."""

    def __init__(self, raw, identity, paths, limits, *, assembly):
        self.identity = identity
        self.limits = limits
        limits.unique_bytes += len(raw)
        self.modes = {}
        self.files = {}
        self.uses = {}

        def action(item, record):
            limits.charge()
            if assembly:
                self.modes[item["attempt"], record["action"]] = record["mode"]

        def observe(item, event):
            limits.charge()
            path = event["path"]
            if path not in paths:
                return False
            attempt, number, op = item["attempt"], event["action"], event["operation"]
            provider, artifact = event["provider"], event["artifact"]
            if assembly:
                if op in trace.FILE_OPERATIONS:
                    key = attempt, number, path
                    if key not in self.files:
                        self.files[key] = _File(provider, artifact)
                    self.files[key].observe(event)
            elif provider is not None and op in ("execve", "read", "pread64"):
                key = attempt, path, provider, artifact
                # v1 publication searched inputs before file_events, so
                # the first execve wins even when a read occurred earlier.
                previous = self.uses.get(key)
                if previous is None or (op == "execve" and previous[0] != "execve"):
                    self.uses[key] = op, number
            return False

        report = trace.replay(io.BytesIO(raw), summary=True, on_action=action, keep_input=observe)
        self.run = report["run_id"]
        self.dropped = report["dropped"]
        limits.charge(len(report["attempts"]))
        self.attempts = {
            row["attempt"]: {k: row[k] for k in ("element", "key", "status", "digest")} for row in report["attempts"]
        }
        self.elements = {row["element"] for row in self.attempts.values()}

    def _gap(self, output):
        self.limits.charge()
        if self.run != output["run"]:
            return "wrong-run"
        if self.dropped != 0:
            return "event-loss"
        attempt = self.attempts.get(output["attempt"])
        if not attempt or attempt["element"] != output["element"] or attempt["key"] != output["key"]:
            return "wrong-attempt"
        if attempt["status"] != "success":
            return "attempt-" + attempt["status"]
        if "cas_tree" in output:
            tree = output["cas_tree"]
            if attempt["digest"] is None:
                return "output-tree-missing"
            if attempt["digest"] != f"{tree['sha256']}/{tree['size']}":
                return "output-tree-mismatch"
        return None

    def publication(self, output, binding):
        if output["element"] not in self.elements:
            raise ValueError(f"No recorded attempt for {output['element']}")
        gap = self._gap(output)
        # Legacy journals can establish use without proving a CAS tree.
        require(gap in (None, "output-tree-missing"), f"input trace {binding['id']}: {gap}")
        staged = binding["staged"]
        key = output["attempt"], staged["path"], staged["provider"], staged["artifact"]
        self.limits.charge()
        if key not in self.uses:
            raise ValueError("No positive trace witness for this staged input")
        operation, action = self.uses[key]
        return {"journal": self.identity.copy(), "operation": operation, "action": action}

    def check(self, output, binding, source, record):
        staged = binding.get("staged")
        if not staged or staged["output"] != output["id"].split(":")[1]:
            return "wrong-staged-output"
        if staged["path"] != source.get("archive", source["path"]):
            return "wrong-staged-path"
        if "use" in binding and binding["use"]["journal"] != self.identity:
            return "stale-journal"
        gap = self._gap(output)
        if gap:
            return gap
        attempt, action = output["attempt"], source["action"]
        self.limits.charge()
        mode = self.modes.get((attempt, action))
        if mode is None:
            return "unknown-action"
        if mode != "syscalls":
            return "action-" + mode
        self.limits.charge()
        event = self.files.get((attempt, action, staged["path"]))
        if event is None:
            return "no-read"
        if event.provider is not None and (event.provider, event.artifact) != (staged["provider"], staged["artifact"]):
            return "wrong-owner"
        if event.ambiguous:
            return "ambiguous-owner"
        if event.read is None:
            return "no-read"
        record["trace"] = {
            "journal": self.identity.copy(),
            "action": action,
            "operation": event.read,
            "tree": self.attempts[attempt]["digest"] if "cas_tree" in output else None,
        }
        return None

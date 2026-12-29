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
"""Check private evidence against a single release occurrence. Never pool loader contexts."""

import io
from collections import defaultdict

from bst_tools.core.json_input import bounded

from .release import _capture, _identity, _open, read_attachment
from .release_records import require
from .trace import replay


def compare_control(output, path):
    control, _ = _capture(path)
    return {
        "transport": control["transport"],
        "inventory_sha256": control["inventory_sha256"],
        "same_transport": output["transport"] == control["transport"],
        "same_inventory": output["inventory_sha256"] == control["inventory_sha256"],
    }


class Observation:
    """An action is useful only within the exact, successfully published attempt."""

    def __init__(self, path, budget):
        with _open(path) as stream:
            raw = bounded(stream, budget)
        self.journal = _identity(raw)
        report = replay(io.BytesIO(raw))
        self.run = report["run_id"]
        self.dropped = report["dropped"]
        self.attempts = {row["attempt"]: row for row in report["attempts"]}

    def check(self, output, binding, source, record):
        staged = binding.get("staged")
        if not staged or staged["output"] != output["id"].split(":")[1]:
            return "wrong-staged-output"
        if staged["path"] != source.get("archive", source["path"]):
            return "wrong-staged-path"
        if "use" in binding and binding["use"]["journal"] != self.journal:
            return "stale-journal"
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
            if attempt["digest"] != f"{tree['sha256']}/{tree['size']}":
                return "output-tree-mismatch"
        action = source["action"]
        if action > len(attempt["actions"]):
            return "unknown-action"
        task = attempt["actions"][action - 1]
        if task["mode"] != "syscalls":
            return "action-" + task["mode"]
        for event in attempt.get("file_events", ()):
            if event["action"] != action or event["path"] != staged["path"]:
                continue
            if not event["provider"]:
                return "ambiguous-owner"
            if any(event[k] != staged[k] for k in ("provider", "artifact")):
                return "wrong-owner"
            if event["operation"] in ("read", "pread64"):
                record["trace"] = {
                    "journal": self.journal,
                    "action": action,
                    "operation": event["operation"],
                    "tree": attempt["digest"] if "cas_tree" in output else None,
                }
                return None
        return "no-read"


class Analysis:
    """Index references into the exact saved native report bound at publication."""

    def __init__(self, path, output, budget):
        ref, data = read_attachment(path, output, budget)
        require(ref == output.get("attachment"), "unbound or stale assembly report")
        self.profile = data["profile"]
        self.digest = ref["sha256"]
        self.transforms = {row["after"]: (i, row) for i, row in enumerate(data["transforms"])}
        self.members = defaultdict(list)
        self.scripts = defaultdict(list)
        self.lto = defaultdict(list)
        self.users = defaultdict(list)
        for i, row in enumerate(data["members"]):
            self.members[row["output_sha256"], row["archive"], row["archive_sha256"]].append((i, row))
        for i, row in enumerate(data.get("lto", ())):
            if row["status"] == "emitted":
                self.lto[row["output_sha256"], row["archive"], row["member"]].append(i)
        for i, row in enumerate(data.get("scripts", ())):
            for j, item in enumerate(row["inputs"]):
                if item["status"] == "matched":
                    for member in item["members"]:
                        self.scripts[row["output_sha256"], item["input"].removeprefix("./"), member].append([i, j])
        for i, row in enumerate(data["requirements"]):
            if row["status"] == "resolved":
                self.users[row["candidates"][0]["path"]].append(
                    {"ref": i, "root": row["root"], "consumer": row["consumer"], "needed": row["needed"]}
                )

    def check(self, step, source, record, limits):
        destination = step["destination"]
        record["report_sha256"] = self.digest
        record["requirements"] = []
        for item in self.users.get(destination["path"], ()):
            limits.entry()
            record["requirements"].append(item)
        if step["operation"] == "copy":
            return None

        # Walk back from the shipped bytes. Never pick a predecessor at a fork.
        current = destination["sha256"]
        target = step.get("linked_sha256", source["sha256"])
        transforms = []
        while current != target:
            limits.check()
            if len(transforms) >= limits.depth:
                return "depth-limit"
            if current not in self.transforms:
                return "missing-transform"
            i, row = self.transforms[current]
            if row["status"] != "matched":
                return "ambiguous-transform"
            transforms.append({"ref": i, "kind": row["kind"], "before": row["before"], "after": current})
            current = row["before"]
        record["transforms"] = transforms[::-1]
        if step["operation"] == "transform":
            return None if transforms else "missing-transform"

        archive = source["archive"]
        members = []
        for i, row in self.members.get((target, archive, source["sha256"]), ()):
            limits.entry()
            name = row["member"]
            members.append(
                {
                    "ref": i,
                    "member": name,
                    "status": row["status"],
                    "map_sha256": row["map_sha256"],
                    "sections": row["sections"],
                    "lto_symbols": row.get("lto_symbols", []),
                    "lto": self.lto.get((target, archive, name), []),
                    "scripts": self.scripts.get((target, archive.removeprefix("./"), name), []),
                }
            )
        record["members"] = members
        if not members:
            return "no-member-evidence"
        if all(row["status"] != "matched" for row in members):
            return "ambiguous-member"
        return None

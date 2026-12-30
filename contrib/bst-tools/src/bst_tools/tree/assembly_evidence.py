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

from collections import defaultdict

from .release import _capture, read_attachment
from .release_records import require


def compare_control(output, path):
    control, _ = _capture(path)
    return {
        "transport": control["transport"],
        "inventory_sha256": control["inventory_sha256"],
        "same_transport": output["transport"] == control["transport"],
        "same_inventory": output["inventory_sha256"] == control["inventory_sha256"],
    }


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

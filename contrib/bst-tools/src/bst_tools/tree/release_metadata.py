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
"""Declared build metadata along release routes, independent of byte and import evidence."""

from collections import defaultdict


def declarations(build):
    """Preserve omission, deduplicate identical declarations and retain all conflicting versions."""
    result = {}
    if "tools" in build:
        versions = _versions(build)
        result["tools"] = [
            {"name": name, "version": version} for name in sorted(versions) for version in versions[name]
        ]
        conflicts = sorted(name for name, values in versions.items() if len(values) > 1)
        if conflicts:
            result["conflicts"] = conflicts
    if "snapshot" in build:
        result["snapshot"] = build["snapshot"]
    return result


def _versions(build):
    versions = defaultdict(set)
    for tool in build.get("tools", ()):
        versions[tool["name"]].add(tool["version"])
    return {name: sorted(values) for name, values in versions.items()}


def _delta(old, new):
    diff = {}
    if ("tools" in old) != ("tools" in new):
        diff["missing_tools"] = "after" if "tools" in old else "before"
    left, right = _versions(old), _versions(new)
    for name in sorted(left.keys() | right.keys()):
        a, b = left.get(name, []), right.get(name, [])
        if len(a) > 1 or len(b) > 1:
            status = "conflict"
        elif a == b:
            continue
        elif "missing_tools" in diff:
            status = "unknown"
        elif not a:
            status = "added"
        elif not b:
            status = "removed"
        else:
            status = "changed"
        diff.setdefault("tools", []).append(
            {
                "name": name,
                "status": status,
                "before": a if "tools" in old else None,
                "after": b if "tools" in new else None,
            }
        )
    a, b = old.get("snapshot"), new.get("snapshot")
    if a != b:
        diff["snapshot"] = {
            "before": a,
            "after": b,
            "status": "unknown" if None in (a, b) else "changed",
        }
    return diff


def _participants(report, witness):
    """Map each output and role to its route indices within this file's witness."""
    found = defaultdict(list)
    for i, ref in enumerate(witness["routes"]):
        hops = report["matches"][ref["match"]]["paths"][ref["path"]]
        for j, hop in enumerate(hops):
            found[hop["source"], "intermediate" if j else "producer"].append(i)
        found[hops[-1]["consumer"], "consumer"].append(i)
    return found


def compare_builds(before, after, changes, *, same_provider):
    """Pair only shared scoped outputs in the same role. Never pair routes by position or digest."""
    previous = before.get("build_metadata", {}).get("builds", {})
    current = after.get("build_metadata", {}).get("builds", {})
    if not previous and not current:
        return {}
    pairs = {}
    for i, row in enumerate(changes):
        if not row["before"] or not row["after"]:
            continue
        old = _participants(before, row["before"])
        new = _participants(after, row["after"])
        for output, role in sorted(old.keys() & new.keys()):
            a, b = before["outputs"][output], after["outputs"][output]
            if not same_provider(a, b):
                continue
            key = a["build"], b["build"]
            if key not in pairs:
                diff = _delta(previous.get(key[0], {}), current.get(key[1], {}))
                if diff:
                    diff.update(before=key[0], after=key[1], routes=[])
                pairs[key] = diff
            if pairs[key]:
                pairs[key]["routes"].append(
                    {
                        "change": i,
                        "output": output,
                        "role": role,
                        "before": old[output, role],
                        "after": new[output, role],
                    }
                )
    return {
        "build_metadata": {
            "format_version": 1,
            "changes": [pairs[k] for k in sorted(pairs) if pairs[k]],
        }
    }


def _snapshot(value):
    return f"{value['sha256']} ({value['size']} bytes)" if value is not None else "undeclared"


def describe(build, data):
    yield f"  Declared build {build}"
    if "tools" in data:
        conflicts = set(data.get("conflicts", ()))
        for tool in data["tools"]:
            suffix = " (conflict)" if tool["name"] in conflicts else ""
            yield f"    {tool['name']} {tool['version']}{suffix}"
        if not data["tools"]:
            yield "    Empty tool list"
    if "snapshot" in data:
        yield f"    Snapshot {_snapshot(data['snapshot'])}"


def _tools(versions):
    return "undeclared" if versions is None else ", ".join(versions) or "absent"


def by_change(report):
    result = defaultdict(list)
    for diff in report.get("build_metadata", {}).get("changes", ()):
        for ref in diff["routes"]:
            result[ref["change"]].append((diff, ref))
    return result


def describe_changes(entries):
    for diff, ref in entries:
        build = diff["before"]
        if build != diff["after"]:
            build += " -> " + diff["after"]
        yield f"  Declared build {build}   {ref['role']} {ref['output']}"
        yield f"    Witness routes   before {ref['before']}   after {ref['after']}"
        if "missing_tools" in diff:
            yield f"    Tool list undeclared on {diff['missing_tools']} side"
        for tool in diff.get("tools", ()):
            yield f"    {tool['name']}   {_tools(tool['before'])} -> {_tools(tool['after'])}   {tool['status']}"
        if "snapshot" in diff:
            item = diff["snapshot"]
            yield f"    Snapshot   {_snapshot(item['before'])} -> {_snapshot(item['after'])}   {item['status']}"

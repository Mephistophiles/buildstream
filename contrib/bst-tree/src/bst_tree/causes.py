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
"""Group observations and trace possible effects through strict build inputs."""

import json

from .input_diff import brief, location, render_inputs
from .keygraph import members


def _side(data):
    # Missing, null, false and zero are different observations. Keep both
    # locations when the winning declaration moved between snapshots.
    if not data["present"]:
        return {"present": False}
    return {
        "present": True,
        "value": data["value"],
        "origins": [s["origin"] for s in data["sources"] if s["selected"]],
    }


def _alias(side, path):
    sources = [s for s in side["sources"] if s["selected"]]
    if len(sources) != 1 or sources[0]["path"] != path:
        return None
    source = sources[0]
    if len(source["references"]) == 1:
        ref = source["references"][0]
        if source["raw"] == "%{" + ref["variable"] + "}":
            return ref


def _derived_inputs(inputs):
    # Only fold an unchanged, exact substitution seen on both sides. A
    # template or an unresolved/cyclic reference is independent evidence.
    refs = {}
    for item in inputs:
        path = item["path"]
        ref = _alias(item["old"], path)
        if ref and ref == _alias(item["new"], path):
            refs[path] = ref["path"]
    paths = {i["path"] for i in inputs}
    result = {}
    for path, target in refs.items():
        seen = {path}
        while target in refs and target not in seen:
            seen.add(target)
            target = refs[target]
        if target in paths and target not in seen:
            result[path] = target
    return result


def _observations(record, change, old, new):
    name = record["name"]
    if record["category"] == "structural":
        yield {"kind": "element", "element": name, "change": record["change"]}
        return
    inputs = record.get("input_changes", ())
    derived = _derived_inputs(inputs)
    if derived:
        record["derived_inputs"] = derived
    for item in inputs:
        if item["path"] in derived:
            continue
        yield {"kind": "input", "path": item["path"], "old": _side(item["old"]), "new": _side(item["new"])}
    for field in ("source_info", "workspace", "kind"):
        if field in record["evidence"]:
            yield {
                "kind": "node",
                "element": name,
                "path": "/" + field,
                "old": change["old"][field],
                "new": change["new"][field],
            }
    for edge in record["edges"]:
        child = edge["to"]
        yield {
            "kind": "edge",
            **edge,
            "old_origin": (old.provenance or {}).get(name, {}).get("dependency_origins", {}).get(child),
            "new_origin": (new.provenance or {}).get(name, {}).get("dependency_origins", {}).get(child),
        }


def _propagate(seeds, links):
    """Expand a frontier of changed consumers once per group, even through cycles."""
    seen = pending = seeds
    while pending:
        bit = pending & -pending
        pending ^= bit
        newly_found = links.get(bit.bit_length() - 1, 0) & ~seen
        seen |= newly_found
        pending |= newly_found
    return seen


def group_causes(old, new, records, changes, names, index, links, input_deltas, metadata):
    """Group before applying any display caps. No graph traversal uses truncated evidence."""
    buckets = {}

    def add(observation, name):
        # Canonical JSON keeps scalar types distinct, including nested values.
        signature = json.dumps(observation, sort_keys=True, ensure_ascii=False)
        if signature not in buckets:
            buckets[signature] = (observation, set())
        buckets[signature][1].add(name)

    for name, record in records.items():
        for observation in _observations(record, changes.get(name), old, new):
            add(observation, name)

    # A runtime edge beneath a build input can change membership even when
    # neither endpoint has a changed key. Record this as a candidate, not an
    # invented local modification of the consumer.
    for name, (lost, gained) in input_deltas.items():
        declared = {edge["to"] for edge in records[name]["edges"]}
        for action, mask in (("removed", lost), ("added", gained)):
            for child in members(mask, names):
                if child not in declared and records.get(child, {}).get("category") != "structural":
                    add({"kind": "build_input", "element": child, "change": action}, name)

    groups = []
    roots = set(old.targets) | set(new.targets)
    for observation, seeds in buckets.values():
        affected = _propagate(sum(1 << index[n] for n in seeds), links)
        related = members(affected, names)
        groups.append(
            {
                "evidence": observation,
                "elements": sorted(seeds),
                "consumers": [n for n in related if n not in seeds],
                "targets": [n for n in related if n in roots],
                "count": len(related),
            }
        )
    groups.sort(key=lambda g: (-g["count"], g["elements"][0], describe(g["evidence"])))
    for record in records.values():
        record["group_ids"] = []
    for number, group in enumerate(groups, 1):
        group["id"] = number
        for name in group["elements"] + group["consumers"]:
            records[name]["group_ids"].append(number)
    return {
        "groups": groups,
        "unexplained": [n for n, r in records.items() if not r["group_ids"]],
        "multiple": [n for n, r in records.items() if len(r["group_ids"]) > 1],
        "context_changes": metadata,
    }


def describe(evidence):
    kind = evidence["kind"]
    if kind == "input":

        def value(side):
            return brief(side["value"], 90) if side["present"] else "[absent]"

        old, new = evidence["old"], evidence["new"]
        origins = new.get("origins") or old.get("origins")
        source = f" ({location(origins[0])})" if origins and len(origins) == 1 else ""
        return f"{evidence['path']}  {value(old)} -> {value(new)}{source}"
    if kind == "edge":
        before, after = ("/".join(evidence[key] or ()) or "none" for key in ("old", "new"))
        origin = evidence["new_origin"] or evidence["old_origin"]
        source = f" ({location(origin)})" if origin else ""
        return f"{evidence['from']} -> {evidence['to']}  [{before} -> {after}]{source}"
    if kind == "node":
        return (
            f"{evidence['element']} {evidence['path']}  {brief(evidence['old'], 90)} -> {brief(evidence['new'], 90)}"
        )
    label = "Build input" if kind == "build_input" else "Element"
    return f"{label} {evidence['change']}  {evidence['element']}"


def render_groups(report):
    def sample(names):
        more = f" (+{len(names) - 10} more)" if len(names) > 10 else ""
        return ", ".join(names[:10]) + more

    lines = [f"Candidate causes ({len(report['groups'])})   |   {len(report['records'])} changed elements"]
    for field, delta in report["context_changes"].items():
        lines.append(f"Context {field}  {brief(delta['old'])} -> {brief(delta['new'])}")
    for group in report["groups"]:
        lines.append(f"\n#{group['id']}  {describe(group['evidence'])}")
        lines.append(f"  Observed in ({len(group['elements'])})  {sample(group['elements'])}")
        for key, label in (("consumers", "Potential consumers"), ("targets", "Targets")):
            if group[key]:
                lines.append(f"  {label} ({len(group[key])})  {sample(group[key])}")
    for key, label in (("multiple", "Multiple candidates"), ("unexplained", "Unexplained")):
        lines.append(f"\n{label} ({len(report[key])})  {sample(report[key])}".rstrip())
    if report["history_requested"]:
        for record in report["records"]:
            if record.get("input_changes"):
                lines.append("\nInput history for " + record["name"])
                lines.append(render_inputs(record["input_changes"], history=True))
    lines.append("Groups can overlap. Use --format json for all members and evidence.")
    lines.extend("Note: " + warning for warning in report["warnings"])
    return "\n".join(lines)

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
"""Plain text inventory, search and baseline comparison reports."""


def render_comparison(diff):
    lines = [f"Baseline SHA-256   {diff['baseline_sha256']}"]
    for field in ("added", "removed", "modified"):
        for item in diff[field]:
            path = item["path"] if field == "modified" else item
            lines.append(f"  {field}   {path!r}")
    changes = diff["requirements"]
    if changes is None:
        lines.append("ELF comparison unavailable — " + ", ".join(diff["gaps"]))
    else:
        lines.append(
            f"New unresolved   {len(changes['new_unresolved'])}   persistent   {changes['persistent_unresolved']}"
        )
        for field in ("new_unresolved", "resolved", "removed_unresolved", "changed_providers"):
            for row in changes[field]:
                lines.append(
                    f"  {field}   root {row['root']!r}   {row['consumer']!r}   {row['kind']} {row['needed']!r}"
                    f"   inherited {row['inherited_rpath']!r}   {row['before']!r} -> {row['after']!r}"
                )
    return lines


def _render_matches(lines, group, matches, report):
    for match in matches:
        lines.append(f"  {group}   {match['path']!r}")
        if "needed" in match:
            candidates = [row["path"] for row in match["candidates"]]
            lines.append(
                f"    root {match['root']!r}   {match['kind']} {match['needed']!r}   {match['status']}   {candidates!r}"
            )
        for edge in match.get("edges", []):
            kind, ref = edge["kind"], edge["ref"]
            if kind == "member":
                member = edge.get("evidence") or report["members"][ref]
                kind = f"{member['archive']!r}({member['member']!r})"
                if "lto_symbols" in member:
                    kind += f" LTO {member['lto_symbols']!r}"
            elif kind == "requirement":
                dep = edge.get("evidence") or report["requirements"][ref]
                kind = f"{dep['kind']} {dep['needed']!r}"
            elif kind == "transform":
                step = edge.get("evidence") or report["transforms"][ref]
                kind = f"{step['kind']} {step['status']}"
            lines.append(f"    {kind}   {edge['from']!r} -> {edge['to']!r}")


def _render_coverage(coverage):
    lines = [
        (
            f"ELF roots without audit   {len(coverage['unaudited'])}   unresolved requirements   {coverage['unresolved']}"
            f"   unmatched members   {coverage['unmatched_members']}"
        )
    ]
    if coverage["elf"] is None:
        lines.append("ELF analysis absent. Use --analyze-elf or --elf JSON.")
    elif not coverage["elf"]["complete"]:
        lines.append("Incomplete bst-elf coverage")
    for field in ("ambiguous_outputs", "lto_gaps", "script_gaps"):
        if coverage.get(field):
            lines.append(f"{field}   {coverage[field]}")
    return lines


def render(report):
    if report["query"] == "sbom-search":
        lines = []
        for image in report["images"]:
            lines.append(f"Image {image['name']!r}   {image['inventory_sha256']}")
            lines.extend(_render_coverage(image["coverage"]))
            if not image["matches"]:
                lines.append("No matching image files with recorded evidence.")
            for group in ("matches", "possible"):
                _render_matches(lines, group, image[group], image)
        return "\n".join(lines)
    files = report["files"]
    coverage = report["coverage"]
    lines = [
        f"Inventory SHA-256   {report['inventory_sha256']}",
        f"Image   {len(files)} files and links   {len(report['members'])} mapped archive members",
        *_render_coverage(coverage),
    ]
    if "comparison" in report:
        return "\n".join(lines + render_comparison(report["comparison"]))
    selection = report.get("selection")
    if not selection:
        for row in files:
            label = row.get("sha256", row.get("target", ""))
            lines.append(f"  {row['path']!r}   {row['type']}   {label!r}")
    else:
        if not selection["matches"]:
            lines.append("No matching image files with recorded evidence.")
        for group in ("matches", "possible"):
            _render_matches(lines, group, selection[group], report)
    for row in report["transforms"]:
        if row["status"] == "ambiguous":
            lines.append(f"  ambiguous {row['kind']}   {row['before']} -> {row['after']}")
    for row in report["lto"]:
        lines.append(
            f"  LTO   {row.get('archive')!r}({row.get('member')!r})   {row.get('symbol')!r}   {row['status']}"
        )
    for script in report["scripts"]:
        for item in script["inputs"]:
            lines.append(
                f"  script {script['script_sha256']}   {item['directives']!r}   {item['input']!r}   {item['status']}"
            )
    for row in report["requirements"]:
        if selection and selection["file"] and row["root"] != selection["file"]:
            continue
        if not selection or row["status"] != "resolved":
            candidates = ", ".join(repr(c["path"]) for c in row["candidates"])
            lines.append(
                f"  root {row['root']!r}   {row['consumer']!r}   {row['kind']} {row['needed']!r}"
                f"   {row['status']}   {candidates}"
            )
    for row in report["members"]:
        if not selection or row["status"] != "matched":
            lines.append(f"  {row['archive']!r}({row['member']!r})   {row['status']}   {row['output_sha256']}")
    if "trace" in report:
        trace = report["trace"]
        lines.append(f"Archive opens by {trace['consumer']!r} in run {trace['run_id']!r}")
        for item in trace["attempts"]:
            lines.append(f"  Attempt {item['attempt']}   {item['status']}   coverage {item['coverage']}")
            for event in item["opens"]:
                lines.append(f"    {event['path']!r}   provider {event['provider']!r}")
    lines.append("Maps and transformations are supplied evidence. Runtime loading was not observed.")
    return "\n".join(lines)

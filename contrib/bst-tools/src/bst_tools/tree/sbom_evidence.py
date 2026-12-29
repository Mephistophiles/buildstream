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
"""Cross-check saved link evidence before comparison or multi-image lookup."""

import re
from collections import defaultdict

from .link_script import correlate_inputs, match_dynamic, valid_directives
from .sbom_report import coverage_counts, transform_graph


def _check(condition, field):
    if not condition:
        raise ValueError(f"Invalid or inconsistent {field}")


def _text(value):
    return isinstance(value, str) and value and "\0" not in value


def _names(values, field):
    _check(isinstance(values, list) and all(_text(v) for v in values), field)


def _digest(value):
    _check(isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value), "SHA-256")
    return value


def _members(report):
    members = {}
    for row in report["members"]:
        status = row["status"]
        _check(status in ("matched", "ambiguous", "unbound"), "member status")
        _check(_text(row["archive"]) and _text(row["member"]), "archive member")
        _check((row["archive_sha256"] is None) == (status == "unbound"), "archive binding")
        if status != "unbound":
            _digest(row["archive_sha256"])
        _names(row["sections"], "member sections")
        _check(row["sections"], "empty member sections")
        _names(row.get("lto_symbols", []), "member LTO symbols")
        key = row["output_sha256"], row["archive"], row["member"]
        _check(key not in members, "duplicate member")
        members[key] = row
    return members


def _verify_lto(rows, members):
    emitted = defaultdict(set)
    resolutions = {}
    for row in rows:
        status = row["status"]
        output = row["output_sha256"]
        if status == "missing-resolution":
            _check(output not in resolutions and "resolution_sha256" not in row, "missing resolution")
            resolutions[output] = None
            continue
        _check(status in ("emitted", "ambiguous", "not-observed", "redefined", "unbound"), "LTO status")
        digest = _digest(row["resolution_sha256"])
        _check(resolutions.setdefault(output, digest) == digest, "LTO resolution")
        _check(_text(row["symbol"]) and _text(row["archive"]), "LTO symbol or archive")
        _names(row["sections"], "LTO sections")
        if row["archive_sha256"] is not None:
            _digest(row["archive_sha256"])
            _check(_text(row["member"]) and status != "unbound", "bound LTO member")
        else:
            # GCC offsets cannot identify a member without an archive binding.
            _check(row["member"] is None or _text(row["member"]), "unbound LTO member")
        if status in ("unbound", "ambiguous"):
            _check(row["sections"], "LTO sections")
        if status == "not-observed":
            _check(not row["sections"], "unobserved LTO sections")
        if status == "emitted":
            key = output, row["archive"], row["member"]
            member = members.get(key)
            _check(
                member
                and member["status"] == "matched"
                and member["archive_sha256"] == row["archive_sha256"]
                and len(row["sections"]) == 1
                and row["sections"][0] in member["sections"],
                "LTO member reference",
            )
            emitted[key].add(row["symbol"])
    for key, member in members.items():
        _check(sorted(emitted[key]) == member.get("lto_symbols", []), "LTO symbol references")


def _verify_scripts(report, files, members):
    by_output = defaultdict(list)
    for member in members.values():
        by_output[member["output_sha256"]].append(member)
    expected = []
    for script in report["scripts"]:
        output = script["output_sha256"]
        _digest(script["script_sha256"])
        _check(isinstance(script["inputs"], list), "script inputs")
        pairs = []
        for item in script["inputs"]:
            _check(_text(item["input"]), "script input")
            _names(item["directives"], "script directives")
            _check(valid_directives(item["directives"]), "script directives")
            pairs.append((item["input"], item["directives"]))
            if "requirements" in item:
                refs = item["requirements"]
                _check(isinstance(refs, list) and all(type(i) is int for i in refs), "script requirements")
        inputs = correlate_inputs(pairs, by_output[output])
        expected.append({"output_sha256": output, "inputs": inputs})
    match_dynamic(expected, report["requirements"], files, report["transforms"])
    for script, verified in zip(report["scripts"], expected):
        for item, actual in zip(script["inputs"], verified["inputs"]):
            for field in ("status", "members", "archive_sha256", "requirements"):
                _check(
                    (field in item) == (field in actual) and item.get(field) == actual.get(field),
                    f"script input {field}",
                )


def _verify_selection(report, files):
    selection = report["selection"]
    for group in (selection["matches"], selection.get("possible", [])):
        _check(isinstance(group, list), "selection matches")
        for match in group:
            _check(match["path"] in files and isinstance(match["edges"], list), "selection path")
            for edge in match["edges"]:
                kind, ref = edge["kind"], edge["ref"]
                if kind == "image":
                    ends = files[ref]["sha256"], ref
                else:
                    table = {"member": "members", "transform": "transforms", "requirement": "requirements"}[kind]
                    _check(type(ref) is int and 0 <= ref < len(report[table]), f"selection {kind} reference")
                    row = report[table][ref]
                    if kind == "member":
                        ends = row["archive_sha256"], row["output_sha256"]
                    elif kind == "transform":
                        ends = row["before"], row["after"]
                    else:
                        ends = row["candidates"][0]["path"], row["consumer"]
                _check((edge["from"], edge["to"]) == ends, "selection edge")


def validate_links(report, files):
    maps = {}
    for table in ("members", "scripts", "lto"):
        rows = report.get(table, [])
        _check(isinstance(rows, list), table)
        for row in rows:
            output, digest = _digest(row["output_sha256"]), _digest(row["map_sha256"])
            _check(maps.setdefault(output, digest) == digest, f"{table} map reference")
    members = _members(report)
    steps = report["transforms"]
    for row in steps:
        _check(row.get("status", "matched") in ("matched", "ambiguous"), "transform status")
    # Keep indices stable for the saved selection. Recompute ambiguity even
    # when a legacy report omits status or supplies a stale matched label.
    graph = transform_graph((r["kind"], _digest(r["before"]), _digest(r["after"])) for r in steps)
    _check(len(graph) == len(steps), "duplicate or identity transform")
    ambiguous = {r["after"] for r in graph if r["status"] == "ambiguous"}
    for row in steps:
        row["status"] = "ambiguous" if row["after"] in ambiguous else "matched"
    if "lto" in report:
        _verify_lto(report["lto"], members)
    if "scripts" in report:
        _verify_scripts(report, files, members)
    if "selection" in report:
        _verify_selection(report, files)

    coverage = report["coverage"]
    for field in ("unresolved", "unmatched_members", "ambiguous_outputs", "lto_gaps", "script_gaps"):
        if field in coverage:
            _check(type(coverage[field]) is int and coverage[field] >= 0, f"coverage.{field}")
    for key, count in coverage_counts(report).items():
        if key in coverage or key in ("unresolved", "unmatched_members"):
            _check(coverage.get(key) == count, f"coverage.{key}, expected {count}")
        coverage[key] = count

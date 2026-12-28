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
"""Mode-aware document and JSON Lines contracts. No optional dependencies."""

import json
from importlib.resources import files

from bst_tools.core.json_input import Budget, records


def _registry():
    return json.loads(files(__package__).joinpath("output-schemas.json").read_text(encoding="utf-8"))


def output_contracts():
    """Enumerate the additional v1 document and JSONL modes."""
    return _registry()["x-contracts"]


def output_schema(command, version, mode, framing):
    registry = _registry()
    matches = [
        item
        for item in registry.pop("x-contracts")
        if item["command"] == command
        and item["version"] == version
        and (mode is None or item["mode"] == mode)
        and item["framing"] == framing
    ]
    if len(matches) != 1:
        raise ValueError(f"Unknown or ambiguous contract: {command} {mode} v{version} {framing}")
    contract = matches[0]
    name = contract["schema"]
    registry["x-contract"] = contract
    success = {"$ref": f"#/$defs/{name}"}
    if framing == "jsonl":
        registry["x-stream"] = registry["$defs"][name]["x-stream"]
    if framing == "json" and command != "bst-diff":
        registry["oneOf"] = [success, {"$ref": "#/$defs/document-error"}]
    else:
        registry.update(success)
    return registry


def _counts(row, fields):
    for field in fields:
        if type(row.get(field)) is not int or row[field] < 0:
            raise ValueError(f"Invalid summary count: {field}")


def validate_stream(
    command, stream, *, mode=None, version=1, record_limit=None, total_limit=None, validate_record=None
):
    """Check framing and totals in constant space. Return the terminal summary.

    Pass a record validator for full payload validation. A valid
    summary may report incomplete coverage. An aborted stream has no summary.
    """
    if type(version) is not int:
        raise ValueError("Expected an integer version")
    schema = output_schema(command, version, mode, "jsonl")
    grammar = schema["x-stream"]
    grep = schema["x-contract"]["schema"] == "grep"
    summary = None
    matches = errors = 0
    for number, row in records(stream, budget=Budget(total_limit), limit=record_limit):
        if summary is not None:
            raise ValueError(f"Record {number} after terminal summary")
        if (
            not isinstance(row, dict)
            or type(row.get("format_version")) is not int
            or row["format_version"] != version
            or row.get("type") not in grammar["kinds"]
        ):
            raise ValueError(f"Invalid {command} record kind or version at line {number}")
        if validate_record is not None:
            validate_record(row)
        kind = row["type"]
        if kind == grammar["terminal"]:
            summary = row
        elif kind == "error":
            errors += 1
        elif kind in ("match", "path"):
            matches += 1
    if summary is None:
        raise ValueError(f"Missing terminal {command} summary ({errors} error records)")
    if grep:
        _counts(summary, ("selected", "searched", "failed", "matched_lines", "matched_files"))
        if (
            summary["matched_lines"] != matches
            or summary["matched_files"] > matches
            or summary["failed"] != errors
            or summary.get("complete") is not (errors == 0)
            or summary["searched"] + errors != summary["selected"]
        ):
            raise ValueError("Inconsistent grep summary")
    else:
        _counts(summary, ("matched_paths",))
        coverage = summary.get("coverage")
        if (
            summary["matched_paths"] != matches
            or not isinstance(coverage, dict)
            or type(coverage.get("complete")) is not bool
            or (coverage["complete"] and (errors or coverage.get("missing") or coverage.get("errors")))
        ):
            raise ValueError("Inconsistent blame summary")
    return summary

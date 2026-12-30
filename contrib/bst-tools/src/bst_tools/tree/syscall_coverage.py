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
"""Versioned, action-local syscall counts shared by replay and dependency review."""

VERSION = 1
INFORMATIONAL = frozenset({"zero-byte-read", "failed-call", "non-event", "non-file-descriptor"})
UNRESOLVED = frozenset(
    {
        "relative-path",
        "undecodable-path",
        "invalid-path",
        "missing-descriptor",
        "unparsed-call",
        "truncated-record",
        "split-call",
    }
)


def validate_counts(counts):
    if not isinstance(counts, dict) or counts.keys() - INFORMATIONAL - UNRESOLVED:
        raise ValueError("Invalid syscall summary categories")
    if any(type(n) is not int or n <= 0 for n in counts.values()):
        raise ValueError("Expected positive syscall counts")
    return sum(counts.get(reason, 0) for reason in UNRESOLVED)


def blocker(item):
    """Return the reason to withhold negative evidence for this attempt."""
    if "missing-syscall-summary" in item["gaps"]:
        return "missing-syscall-summary"
    if item["unresolved"]:
        return "unresolved-syscalls" if "syscall_coverage" in item else "legacy-unresolved-syscalls"
    return None


def details(item):
    coverage = item.get("syscall_coverage")
    if coverage:
        for record in coverage["actions"]:
            if record["counts"]:
                counts = ", ".join(f"{key}={value}" for key, value in sorted(record["counts"].items()))
                yield f"action {record['action']}   {counts}"
    if item["unresolved"]:
        source = "unresolved" if coverage else "unclassified legacy"
        unit = "line" if item["unresolved"] == 1 else "lines"
        yield f"Build suggestions withheld. {item['unresolved']} {source} syscall {unit} could hide input use."
    if "missing-syscall-summary" in item["gaps"]:
        yield "Build suggestions withheld. A syscall action has no final summary."

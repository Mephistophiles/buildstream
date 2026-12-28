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
"""Comparable evidence for graph snapshots, timing samples and log keys."""

import re

from .json_values import same_value


def build_context(metadata):
    return {field: metadata.get(field) for field in ("project", "bst_version", "options", "strict")}


def _known(field, value):
    if field == "strict":
        return type(value) is bool
    if field == "options":
        return isinstance(value, dict) and all(isinstance(v, str) for v in value.values())
    return isinstance(value, str) and bool(value.strip())


def compare_context(left, right):
    """Compare only recorded inputs. Missing evidence on both sides is still unknown."""
    result = {}
    for field, a in build_context(left).items():
        b = right.get(field)
        if not (_known(field, a) and _known(field, b)):
            result[field] = "unknown"
        elif not same_value(a, b) or (field == "strict" and not a):
            result[field] = "conflicting"
        else:
            result[field] = "matching"
    return result


def require_context(left, right):
    issues = [f"{k} {v}" for k, v in compare_context(left, right).items() if v != "matching"]
    if issues:
        raise ValueError("Incompatible build context: " + ", ".join(issues))


def series_context(metadata, previous):
    """Existing series may lack metadata, but all samples must agree on what was recorded."""
    current = build_context(metadata)
    if current["strict"] is not True:
        raise ValueError("Strict snapshot required")
    if previous is not None:
        if any(not same_value(current[k], previous[k]) for k in ("bst_version", "options")):
            raise ValueError("BuildStream version or project options differ")
        # Early snapshots did not record project names. Keep the last known
        # identity across gaps so A, unknown, B cannot hide a project switch.
        if current["project"] and previous["project"] and current["project"] != previous["project"]:
            raise ValueError("BuildStream projects differ")
        current["project"] = current["project"] or previous["project"]
    return current


def key_evidence(expected, observed):
    """Classify a scheduler key against a full key. A prefix cannot establish identity."""
    if not expected or not re.fullmatch("[0-9a-f]{64}", expected) or not re.fullmatch("[0-9a-f]{1,64}", observed):
        return "missing"
    if not expected.startswith(observed):
        return "mismatch"
    return "full" if expected == observed else "prefix"

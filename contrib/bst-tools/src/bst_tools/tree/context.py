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


_CORE = ("project", "bst_version", "options", "strict")
_PLUGIN = "plugins_sha256"


def build_context(metadata):
    result = {field: metadata.get(field) for field in _CORE}
    digest = metadata.get(_PLUGIN)
    if digest is not None:
        if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
            raise ValueError("Invalid plugins_sha256 fingerprint")
        result[_PLUGIN] = digest
    return result


def _known(field, value):
    if field == "strict":
        return type(value) is bool
    if field == "options":
        return isinstance(value, dict) and all(isinstance(k, str) and isinstance(v, str) for k, v in value.items())
    return isinstance(value, str) and bool(value.strip())


class ContextSeries:
    """Keep the first known value through gaps, without upgrading unknown evidence."""

    def __init__(self):
        self.known = {}
        self.fields = {}
        self.settings = None

    def add(self, metadata):
        current = build_context(metadata)
        for field in (*_CORE, _PLUGIN):
            value = current.get(field)
            if self.fields.get(field) == "conflicting":
                continue
            if not _known(field, value):
                self.fields[field] = "unknown"
                continue
            first = self.known.setdefault(field, value)
            if not same_value(first, value) or (field == "strict" and not value):
                self.fields[field] = "conflicting"
            else:
                self.fields.setdefault(field, "matching")

    def snapshot(self, metadata):
        """Series require strict mode and consistent engine/options, including gaps."""
        if metadata.get("strict") is not True:
            raise ValueError("Strict snapshot required")
        settings = metadata.get("bst_version"), metadata.get("options")
        if self.settings is not None and not same_value(settings, self.settings):
            raise ValueError("BuildStream version or project options differ")
        self.settings = settings
        self.add(metadata)
        if self.fields["project"] == "conflicting":
            raise ValueError("BuildStream projects differ")

    def decision(self):
        fields = self.fields.copy() or dict.fromkeys((*_CORE, _PLUGIN), "unknown")
        return {"status": _status(fields), "fields": fields}


def _status(fields):
    for status in ("conflicting", "unknown"):
        if status in fields.values():
            return status
    return "matching"


def validate_decision(decision):
    fields = decision.get("fields") if isinstance(decision, dict) else None
    if (
        not isinstance(fields, dict)
        or not set((*_CORE, _PLUGIN)).issubset(fields)
        or any(state not in ("matching", "unknown", "conflicting") for state in fields.values())
        or decision.get("status") != _status(fields)
    ):
        raise ValueError("Invalid build context decision")


def compare_context(left, right):
    series = ContextSeries()
    series.add(left)
    series.add(right)
    return series.fields


def describe_context(decision):
    issues = [f"{k} {v}" for k, v in decision["fields"].items() if v != "matching"]
    return "Build context " + decision["status"] + (" (" + ", ".join(issues) + ")" if issues else "")


def require_context(left, right, *, exact_plugins=False, allow_drift=False):
    fields = compare_context(left, right)
    issues = [f"{k} {fields[k]}" for k in _CORE if fields[k] != "matching"]
    if fields[_PLUGIN] == "conflicting" and not allow_drift:
        issues.append("plugins_sha256 conflicting (plugins-mismatch)")
    if exact_plugins and fields[_PLUGIN] == "unknown" and left.get(_PLUGIN) != right.get(_PLUGIN):
        issues.append("plugins_sha256 unknown on one side")
    if issues:
        raise ValueError("Incompatible build context: " + ", ".join(issues))


def key_evidence(expected, observed):
    """Classify a scheduler key against a full key. A prefix cannot establish identity."""
    if not expected or not re.fullmatch("[0-9a-f]{64}", expected) or not re.fullmatch("[0-9a-f]{1,64}", observed):
        return "missing"
    if not expected.startswith(observed):
        return "mismatch"
    return "full" if expected == observed else "prefix"

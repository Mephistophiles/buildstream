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
"""Portable context for deciding whether a missing trace witness can guide review."""

import hashlib
import json
import re

_FIELDS = ("project_sha256", "options_sha256", "plugins_sha256")


def fingerprint(value):
    data = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(data.encode("ascii")).hexdigest()


def context(project, options, plugins_sha256):
    """Fingerprint only explicit project inputs. An empty option map is known."""
    if plugins_sha256 is not None and not _digest(plugins_sha256):
        raise ValueError("Invalid snapshot plugin fingerprint")
    return {
        "format_version": 1,
        "project_sha256": fingerprint(project) if isinstance(project, str) and project.strip() else None,
        "options_sha256": fingerprint(options)
        if isinstance(options, dict) and all(isinstance(k, str) and isinstance(v, str) for k, v in options.items())
        else None,
        "plugins_sha256": plugins_sha256,
    }


def _digest(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value) is not None


def validate_context(value):
    if not isinstance(value, dict) or type(value.get("format_version")) is not int or value["format_version"] != 1:
        raise ValueError("Unsupported trace context version")
    if value.keys() - {"format_version", *_FIELDS} or any(
        value.get(k) is not None and not _digest(value[k]) for k in _FIELDS
    ):
        raise ValueError("Invalid trace context fields")
    return value


def compatibility(report, graph):
    """Check all available fields, including version on pre-extension journals."""
    if graph is None:
        return {"status": "unknown", "reasons": ["missing-snapshot"]}
    metadata = graph.metadata
    version = metadata.get("bst_version")
    expected = context(metadata.get("project"), metadata.get("options"), metadata.get("plugins_sha256"))
    recorded = report.get("context", {})
    reasons = []
    if not isinstance(version, str) or not version.strip():
        reasons.append("missing-bst-version")
    elif report["bst_version"] != version:
        reasons.append("bst-version-mismatch")
    for field in _FIELDS:
        name = field.removesuffix("_sha256")
        if expected[field] is None or recorded.get(field) is None:
            reasons.append(f"missing-{name}")
        elif recorded[field] != expected[field]:
            reasons.append(f"{name}-mismatch")
    conflict = any(reason.endswith("-mismatch") for reason in reasons)
    return {"status": "conflicting" if conflict else "unknown" if reasons else "matching", "reasons": reasons}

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
"""Offline review bindings for explicit tar pairs, local digests and saved reports."""

from dataclasses import dataclass
from pathlib import Path

from bst_tools.core.json_input import Budget, read_json


@dataclass(frozen=True)
class TreePair:
    before: str
    after: str
    directory: str | None = None
    database: str | None = None


def read_report(path, budget=None):
    data = read_json(path, budget)
    if (
        not isinstance(data, dict)
        or type(data.get("format_version")) is not int
        or data["format_version"] != 1
        or data.get("comparison") != "artifacts"
        or not isinstance(data.get("changes"), list)
    ):
        raise ValueError(f"Expected a bst-diff v1 artifact report in {path}")
    seen = set()
    for item in data["changes"]:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("path"), str)
            or not item["path"]
            or item["path"] in seen
            or item.get("change") not in ("added", "removed", "modified", "unchanged")
            or not all(k in item and (item[k] is None or isinstance(item[k], dict)) for k in ("old", "new"))
        ):
            raise ValueError(f"Invalid or duplicate file change in {path}")
        seen.add(item["path"])
    previews = data.get("text_diffs", {})
    analyses = data.get("analyses", [])
    if (
        not isinstance(previews, dict)
        or not all(isinstance(v, str) for v in previews.values())
        or not isinstance(analyses, list)
        or not all(
            isinstance(a, dict)
            and isinstance(a.get("tool"), str)
            and isinstance(a.get("status"), str)
            and (a.get("path") is None or isinstance(a["path"], str))
            for a in analyses
        )
    ):
        raise ValueError(f"Invalid artifact analyses or text diffs in {path}")
    return data


def attachments(args, names):
    budget = Budget()
    result = {}
    for name, *paths in args.artifact_report + args.archives:
        if name not in names or name in result:
            raise ValueError(f"Unknown or duplicate artifact element: {name}")
        if len(paths) == 1:
            result[name] = read_report(paths[0], budget)
        else:
            if any(not Path(p).is_file() for p in paths):
                raise ValueError(f"Expected two local archive files for {name}")
            result[name] = tuple(paths)
    for name, old, new in args.cas_trees:
        if name not in names or name in result:
            raise ValueError(f"Unknown or duplicate artifact element: {name}")
        try:
            from bst_tools.cas.index import digest_parts
        except ImportError as error:
            raise ValueError("CAS review requires bst-tools[cas]") from error
        digest_parts(old)
        digest_parts(new)
        result[name] = TreePair(old, new, args.cas_directory, args.cas_index)
    return result


def binding_label(name, attachment, before, after):
    """Snapshot nodes carry keys, but no authoritative files-tree digest."""
    manual = "Manual association"
    if not isinstance(attachment, dict) or "providers" not in attachment:
        return manual
    providers = attachment["providers"]
    if not isinstance(providers, list) or len(providers) != 2:
        raise ValueError(f"Expected before and after providers for {name}")
    labels = []
    for side, graph, provider in zip(("Before", "After"), (before, after), providers):
        if not isinstance(provider, dict) or provider.get("source") not in ("cas", "archive", "checkout"):
            raise ValueError(f"Invalid {side} artifact provider for {name}")
        element, key = provider.get("element"), provider.get("key")
        if any(v is not None and (not isinstance(v, str) or not v) for v in (element, key, provider.get("tree"))):
            raise ValueError(f"Invalid {side} artifact identity for {name}")
        node = graph.nodes.get(name)
        if element is not None and (element != name or node is None):
            raise ValueError(f"{side} artifact element mismatch for {name}")
        if key and (node is None or (node["key"] and key != node["key"])):
            raise ValueError(f"{side} artifact key mismatch for {name}")
        if provider["source"] != "archive" and element and key and node["key"]:
            labels.append(f"{side} element and key match")
        else:
            labels.append(f"{side} manual association")
    return " · ".join(labels)

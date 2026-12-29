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
"""Search independent inventories without pooling link evidence across images."""

import re

from bst_tools.core.paths import normalize_path

from .sbom_diff import read_baseline
from .sbom_report import select

_TABLE = {"member": "members", "transform": "transforms", "requirement": "requirements"}


def _digest(value):
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
        raise ValueError("Invalid SHA-256 digest in sbom report")
    return value


def read_report(path, budget=None):
    with open(path, "rb") as stream:
        return read_baseline(stream, budget)


def _search_one(report, provider, filename, needed):
    files = {row["path"]: row for row in report["files"]}
    if needed is not None:
        matches = []
        for row in report["requirements"]:
            if row["needed"] != needed:
                continue
            match = {**row, "path": row["consumer"]}
            if row["status"] == "resolved":
                match["provider_sha256"] = files[row["candidates"][0]["path"]]["sha256"]
            matches.append(match)
        return matches, []
    if filename is not None and filename not in files:
        return [], []
    selected = select(report, files, provider, filename)
    for match in selected["matches"] + selected["possible"]:
        for edge in match["edges"]:
            if edge["kind"] in _TABLE:
                edge["evidence"] = report[_TABLE[edge["kind"]]][edge["ref"]]
    return selected["matches"], selected["possible"]


def search(reports, *, provider=None, filename=None, needed=None):
    if sum(value is not None for value in (provider, filename, needed)) != 1:
        raise ValueError("Select exactly one of --provider, --file or --needed for image search")
    if provider is not None:
        _digest(provider)
    if filename is not None:
        filename = normalize_path(filename)
    if needed is not None and not needed:
        raise ValueError("Empty ELF requirement")
    images = {}
    for name, report in reports:
        if not name.strip() or name in images:
            raise ValueError("Each image needs a unique nonempty name")
        matches, possible = _search_one(report, provider, filename, needed)
        images[name] = {
            "name": name,
            "inventory_sha256": report["inventory_sha256"],
            "coverage": report["coverage"],
            "profile": report["profile"],
            "matches": matches,
            "possible": possible,
        }
    return {
        "query": "sbom-search",
        "format_version": 1,
        "provider": provider,
        "file": filename,
        "needed": needed,
        "images": [images[name] for name in sorted(images)],
    }

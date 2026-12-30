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
"""Public release metadata. No file names in this document select host inputs."""

import re


def require(condition, message):
    if not condition:
        raise ValueError(f"Invalid release: {message}")


def fields(record, required, optional=()):
    require(isinstance(record, dict), "expected an object")
    missing = set(required) - record.keys()
    require(not missing, "missing required fields " + ", ".join(sorted(missing)))
    require(record.keys() <= set(required) | set(optional), "unexpected field in public metadata")


def token(value, label):
    require(isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.+-]{0,127}", value), label)


def relative(value, label):
    require(isinstance(value, str) and 0 < len(value) <= 512, label)
    for part in value.split("/"):
        token(part, label)


def sha(value):
    require(isinstance(value, str) and re.fullmatch("[a-f0-9]{64}", value), "expected a full SHA-256 digest")


def digest_size(value):
    fields(value, ("sha256", "size"))
    sha(value["sha256"])
    require(type(value["size"]) is int and value["size"] >= 0, "invalid byte length")


def revision(value):
    if value is not None:
        require(isinstance(value, str) and re.fullmatch("[a-f0-9]{40}(?:[a-f0-9]{24})?", value), "full revision")


def _build(row):
    fields(
        row,
        (
            "id",
            "repository",
            "revision",
            "source",
            "source_state",
            "producer",
            "architecture",
            "configuration",
            "run",
            "attempt",
        ),
        ("source_manifest_sha256", "snapshot", "tools"),
    )
    for key in ("producer", "architecture", "configuration", "run"):
        token(row[key], key)
    relative(row["repository"], "repository ID")
    revision(row["revision"])
    if row["source"] != ".":
        relative(row["source"], "source location")
    require(row["source_state"] in ("clean", "dirty", "unknown"), "source state")
    require(type(row["attempt"]) is int and row["attempt"] > 0, "attempt number")
    if "source_manifest_sha256" in row:
        sha(row["source_manifest_sha256"])
    if "snapshot" in row:
        digest_size(row["snapshot"])
    tools = row.get("tools", [])
    require(isinstance(tools, list), "tool versions")
    for tool in tools:
        fields(tool, ("name", "version"))
        token(tool["name"], "tool name")
        token(tool["version"], "tool version")


def qualified_element(element):
    require(isinstance(element, str) and len(element) <= 512, "qualified element")
    for part in element.split(":"):
        relative(part, "element path")
        require(part.endswith(".bst"), "element name")


def _output(row, build, published):
    required = ("id", "build", "slot")
    optional = ("element", "key", "cas_tree")
    if published:
        required += ("transport", "inventory_sha256", "report", "media_type")
        optional += ("attachment",)
    fields(row, required, optional)
    token(row["slot"], "output slot")
    if build["producer"] == "buildstream" or "element" in row or "key" in row:
        qualified_element(row.get("element"))
        sha(row.get("key"))
    if "cas_tree" in row:
        digest_size(row["cas_tree"])
    if published:
        require(row["media_type"] == "application/x-tar", "media type")
        digest_size(row["transport"])
        sha(row["inventory_sha256"])
        for key in ("report", "attachment"):
            if key not in row:
                continue
            ref = row[key]
            fields(ref, ("format_version", "sha256", "size", "binding"))
            require(type(ref["format_version"]) is int and ref["format_version"] == 1, "native report version")
            digest_size({"sha256": ref["sha256"], "size": ref["size"]})
            require(ref["size"] > 0, "empty report")
            allowed = ("generated",) if key == "report" else ("inventory-only", "declared-transport")
            require(ref["binding"] in allowed, "report binding")


def _input(row, published, outputs):
    required = ("id", "build", "declaration", "repository", "revision", "release", "expected")
    if published:
        required += ("status",)
    optional = ("kind", "line", "ref", "output", "manifest_sha256", "architecture", "configuration", "staged")
    fields(row, required, optional + (("observed", "use") if published else ()))
    if "kind" in row:
        require(row["kind"] in ("junction", "vcs", "archive", "vendor"), "input kind")
    if "line" in row:
        require(type(row["line"]) is int and row["line"] > 0, "declaration line")
    if "ref" in row:
        relative(row["ref"], "ref label")
    for name in ("output", "architecture", "configuration"):
        if name in row:
            token(row[name], name)
    if "manifest_sha256" in row:
        sha(row["manifest_sha256"])
    if "staged" in row:
        staged = row["staged"]
        fields(staged, ("output", "provider", "artifact", "path"))
        token(staged["output"], "consuming output")
        target = outputs.get(staged["output"])
        require(target and target["build"] == row["build"] and "element" in target, "staged consumer")
        require(isinstance(staged["path"], str) and staged["path"].startswith("/"), "staged path")
        relative(staged["path"][1:], "staged path")
        relative(staged["artifact"], "artifact name")
        require(isinstance(staged["provider"], str) and len(staged["provider"]) <= 512, "provider")
        for part in staged["provider"].split(":"):
            relative(part, "provider")
    if "use" in row:
        require("staged" in row and "observed" in row, "use requires a verified staged input")
        use = row["use"]
        fields(use, ("journal", "action", "operation"))
        digest_size(use["journal"])
        require(use["journal"]["size"] > 0, "empty use journal")
        require(type(use["action"]) is int and use["action"] > 0, "use action")
        require(use["operation"] in ("read", "pread64", "execve"), "use operation")
    relative(row["declaration"], "input declaration")
    relative(row["repository"], "upstream repository")
    revision(row["revision"])
    token(row["release"], "upstream release")
    digest_size(row["expected"])
    if published:
        if "observed" in row:
            digest_size(row["observed"])
            require(row["observed"] == row["expected"] and row["status"] == "matched", "input bytes disagree")
        else:
            require(row["status"] == "unverified", "missing input observation")


def validate_records(data, *, published):
    """Check a producer spec before binding, or its complete published form."""
    required = ("format_version", "release", "builds", "outputs")
    if published:
        required += ("query", "provenance", "inputs")
    fields(data, required, () if published else ("inputs",))
    require(type(data["format_version"]) is int and data["format_version"] == 1, "release version")
    token(data["release"], "release ID")
    if published:
        require(data["query"] == "sbom-release" and data["provenance"] == "manual", "release kind or trust label")
    builds, outputs, ids, slots, used = {}, {}, set(), set(), set()
    for table in ("builds", "outputs", "inputs"):
        rows = data.get(table, [])
        require(isinstance(rows, list) and (rows or table == "inputs"), table)
        for row in rows:
            require(isinstance(row, dict), table)
            token(row.get("id"), "record ID")
            require(row["id"] not in ids, "duplicate record ID")
            ids.add(row["id"])
            if table == "builds":
                _build(row)
                builds[row["id"]] = row
                continue
            token(row.get("build"), "build reference")
            require(row["build"] in builds, "unknown build reference")
            if table == "outputs":
                _output(row, builds[row["build"]], published)
                outputs[row["id"]] = row
                slot = row["build"], row.get("element"), row["slot"]
                require(slot not in slots, "conflicting output slot")
                slots.add(slot)
                used.add(row["build"])
            else:
                _input(row, published, outputs)
    require(used == builds.keys(), "build without an output")

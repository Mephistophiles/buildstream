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
"""Check scope-bound destinations independently of selected assembly routes."""

from collections import defaultdict

from bst_tools.core.json_input import bounded, decode
from bst_tools.core.paths import normalize_path

from .containment import identity
from .release import _identity, _open
from .release_records import digest_size, fields, require

GAPS = {"missing-output", "missing-inventory", "unmapped-destination", "incomplete-assembly"}
ABSENT = "required-path-absent"


def _read(path, scope):
    with _open(path) as stream:
        raw = bounded(stream, scope.budget)
    data = decode(raw)
    fields(data, ("format_version", "scope_sha256", "paths"))
    require(type(data["format_version"]) is int and data["format_version"] == 1, "expectations version")
    require(data["scope_sha256"] == scope.digest, "stale expectations scope")
    paths = data["paths"]
    require(isinstance(paths, list) and 0 < len(paths) <= 100000, "expected 1 to 100000 required paths")
    outputs = {b["id"] + ":" + o["id"] for b in scope.bundles for o in b["outputs"]}
    seen = set()
    for row in paths:
        fields(row, ("output", "path"), ("generated",))
        output, name = row["output"], row["path"]
        require(isinstance(output, str) and output in outputs, "expected output outside scope")
        require(isinstance(name, str) and name != "/" and normalize_path(name) == name, "absolute expected path")
        require((output, name) not in seen, "duplicate expected destination")
        seen.add((output, name))
        if "generated" in row:
            generated = row["generated"]
            fields(generated, ("reason", "sha256", "size"))
            note = generated["reason"]
            require(
                isinstance(note, str) and note.strip() and note.isprintable() and len(note) <= 512,
                "expected a generated file explanation",
            )
            digest_size({k: generated[k] for k in ("sha256", "size")})
    return _identity(raw), paths


class DestinationReview:
    """Collect just the evidence needed after the live scope is released."""

    def __init__(self, path):
        self.path = path
        self.inventories = {}
        self.checks = None

    def collect(self, assembly):
        scope = assembly.scope
        # Share the regular file names for the opposite-side route checks.
        names = {key: frozenset(files) for key, files in assembly.files.items()}
        self.inventories = {name: names[key] for name, key in scope.graph.outputs.items() if key in names}
        if self.path is None:
            return

        manifest, paths = _read(self.path, scope)
        final = defaultdict(list)
        replaced = set()
        for row in assembly.report["history"]:
            if row["to"] is None:
                continue
            key = row["consumer"], row["to"]["path"]
            if row["replaced_by"] is None:
                final[key].append(row)
            else:
                replaced.add(key)

        results = []
        for item in paths:
            output, path = key = item["output"], item["path"]
            writer = final.get(key)
            generated = item.get("generated")
            require(not (generated and key in assembly.writes), "generated path also has an assembly writer")
            result = dict(item)
            if output not in scope.outputs:
                reason = "missing-output"
            elif output not in scope.complete_inventories:
                reason = "missing-inventory"
            elif path not in self.inventories[output]:
                reason = ABSENT
            elif not assembly.replayed:
                reason = "incomplete-assembly"
            elif generated:
                actual = assembly.files[scope.graph.outputs[output]][path]
                require(identity(generated) == actual, "stale generated file identity")
                reason = "documented-generated"
            elif writer and all(row["status"] == "delivered" for row in writer):
                reason = "verified-replacement" if key in replaced else "verified-write"
                result["step"] = writer[0]["step"]
            else:
                reason = "unmapped-destination"
            results.append(dict(result, reason=reason))
        self.checks = {"manifest": manifest, "paths": results}

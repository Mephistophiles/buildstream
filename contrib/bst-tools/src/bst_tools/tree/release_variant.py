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
"""Match installed roots to public declarations without adding edges to the release graph."""

from dataclasses import dataclass


@dataclass(frozen=True)
class CachedVariant:
    repository: str
    element: str
    key: str
    roots: frozenset[tuple[str, int] | None]
    observation: dict | None = None

    def selector(self):
        return {"repository": self.repository, "element": self.element, "key": self.key}

    def select(self, scope):
        roots = self.roots - {None}
        if not self.roots:
            scope.gap("missing-cas-key", self.element)
        if None in self.roots:
            scope.gap("missing-cas-files", self.element)
        if len(roots) > 1:
            scope.gap("ambiguous-cas-files", self.element)

        evidence = {}
        candidates = []
        for output, row in scope.outputs.items():
            if row["repository"] != self.repository or row.get("element") != self.element:
                continue
            tree = row.get("cas_tree")
            same_key = row["key"] == self.key
            if tree is None:
                status = "missing"
                if same_key:
                    scope.gap("missing-cas-declaration", output)
            elif not roots:
                status = "unknown"
            elif (tree["sha256"], tree["size"]) in roots:
                status = "matched"
                if same_key:
                    candidates.append(output)
            else:
                status = "conflict" if same_key else "different"
                if same_key:
                    scope.gap("conflicting-cas-tree", output)
            evidence[output] = {"same_key": same_key, "files": status}

        if not evidence:
            scope.gap("missing-cas-element", self.element)
        return {
            **self.selector(),
            **({"observation": self.observation} if self.observation else {}),
            "files_roots": len(roots),
            "candidates": candidates,
            "ambiguous": len(roots) > 1 or len(candidates) > 1,
            "declarations": evidence,
        }


def describe_variant(search):
    if variant := search.get("cas_variant"):
        yield f"CAS   {variant['repository']}   {variant['element']}   {variant['key']}"
        if capture := variant.get("observation"):
            yield f"Observation #{capture['sequence']}   {capture['scope']}   {capture['id']}"
        yield f"Observed files roots   {variant['files_roots']}   Declared candidates   {len(variant['candidates'])}"
        if variant["ambiguous"]:
            yield "Ambiguous CAS association. All matching output slots are retained."
        for output, evidence in variant["declarations"].items():
            key = "same" if evidence["same_key"] else "different"
            row = search["outputs"][output]
            yield f"  {output}   key {key}   files {evidence['files']}   slot {row['slot']}"
            if row.get("cas_tree") and evidence["same_key"]:
                tree = row["cas_tree"]
                yield f"    Declared root   {tree['sha256']}/{tree['size']}"
        yield "A matching declaration alone does not establish import or delivery."

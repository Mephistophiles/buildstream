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
"""Bounded release queries. Import chains and containment paths stay independent."""

from collections import defaultdict, deque

from bst_tools.core.paths import normalize_path

from .containment import ref
from .nested_tar import Limits, Stop
from .release_metadata import describe
from .release_records import relative, require, revision, sha
from .release_scope import Collection
from .release_variant import describe_variant


def _select(scope, output, source_revision, element, digest, from_release):
    if from_release is not None:
        require(any(b["id"] == from_release for b in scope.bundles), "unknown bundle ID")
        return [key for key in scope.outputs if key.startswith(from_release + ":")]
    if output is not None:
        if output not in scope.outputs:
            require(
                any(output == b["id"] + ":" + o["id"] for b in scope.bundles for o in b["outputs"]),
                "unknown scoped output",
            )
            return []
        return [output]
    if source_revision:
        repo, commit = source_revision
        relative(repo, "repository")
        revision(commit)
        return [
            key
            for key, row in scope.outputs.items()
            if (row["repository"], row["revision"], row["source_state"]) == (repo, commit, "clean")
        ]
    if digest is not None:
        sha(digest)
        return [key for key, row in scope.outputs.items() if row["transport"]["sha256"] == digest]
    if element is not None:
        require(element and len(element) <= 512, "element")
        return [key for key, row in scope.outputs.items() if row.get("element") == element]
    return list(scope.outputs)


class Routes:
    def __init__(self, scope, upstream, relation, assembly):
        self.assembly = assembly
        self.scope = scope
        self.graph = scope.graph
        self.limits = self.graph.limits
        self.upstream = upstream
        self.relation = relation
        self.imports = defaultdict(list)
        self.physical = {}
        self.verified = {}
        for row in scope.inputs.values():
            if row["source"] and row["status"] == "matched":
                # One witness suffices here. The import query preserves every declaration.
                self.verified.setdefault((row["build"], row["source"]), row["id"])
        self.matches = {}
        self.count = 0
        if relation in ("all", "contained"):
            self.physical = self.graph.edges(not upstream)
            for stop in self.graph.stops:
                scope.gap(stop["reason"], stop["node"], stop["path"])
            scope.omitted += self.graph.omitted
        if relation not in ("contained", "assembled"):
            for key, row in scope.inputs.items():
                if not row["source"]:
                    continue
                if relation in ("verified", "build-use") and row["status"] != "matched":
                    scope.gap("unverified-input", key)
                    continue
                if relation == "build-use":
                    if "use" not in row:
                        scope.gap("use-unknown", key)
                        continue
                    if len(scope.by_build[row["build"]]) > 1:
                        scope.gap("use-unknown-for-siblings", key)
                self.imports[row["build"] if upstream else row["source"]].append(row)

    def _declarations(self, key):
        scope = self.scope
        index = scope.outputs[key]["build"] if self.upstream else key
        for row in self.imports.get(index, ()):
            ends = [row["source"]] if self.upstream else scope.by_build[row["build"]]
            for end in ends:
                self.limits.check()
                consumer = key if self.upstream else end
                evidence = ["declared"]
                if row["status"] == "matched":
                    evidence.append("verified")
                if "use" in row and consumer.split(":")[1] == row["staged"]["output"]:
                    evidence.append("build-use")
                if self.relation == "all" or self.relation in evidence:
                    yield (
                        end,
                        {
                            "source": row["source"],
                            "consumer": consumer,
                            "input": row["id"],
                            "relations": evidence,
                        },
                    )

    def _archives(self, key, path):
        for child, edge in self.physical.get(self.graph.outputs[key], ()):
            self.limits.check()
            if path is not None and edge["path"] != path:
                continue
            for end in self.graph.nodes[child]["outputs"]:
                source, consumer = (end, key) if self.upstream else (key, end)
                build = self.scope.outputs[consumer]["build"]
                yield (
                    end,
                    {
                        "source": source,
                        "consumer": consumer,
                        "path": edge["path"],
                        "verified_input": self.verified.get((build, source)),
                        "evidence": edge["evidence"],
                        "relations": ["contained"],
                    },
                )

    def search(self, starts, destination):
        # Every route remains in one evidence family. Do not concatenate
        # declared dependency edges and byte edges into a delivery claim.
        queue = deque()
        for start in starts:
            if len(queue) == self.limits.paths:
                self.scope.gap("path-limit", start)
                break
            queue.append(((start,), [], None))
        try:
            while queue:
                trail, hops, lane = queue.popleft()
                key = trail[-1]
                self.limits.check()
                if hops:
                    if not self.assembly or self.assembly.selected(hops):
                        self.matches.setdefault(key, []).append(hops)
                    self.count += 1
                lanes = ("assembly",) if self.assembly else ("import", "archive")
                for kind in lanes if lane is None else (lane,):
                    if kind == "assembly":
                        links = self.assembly.edges(key, hops, destination)
                    elif kind == "import":
                        links = self._declarations(key)
                    else:
                        links = self._archives(key, destination if not hops else None)
                    for end, hop in links:
                        self.limits.check()
                        if len(hops) >= self.limits.depth:
                            self.scope.gap("depth-limit", key)
                            break
                        if end in trail:
                            self.scope.gap("cycle", key)
                            continue
                        if self.count + len(queue) >= self.limits.paths:
                            self.scope.gap("path-limit", key)
                            break
                        queue.append(((*trail, end), [*hops, hop], kind))
        except Stop as exc:
            self.scope.gap(str(exc), key)


def query(
    path,
    bundles,
    *,
    output=None,
    source_revision=None,
    element=None,
    digest=None,
    cas_variant=None,
    destination=None,
    relation=None,
    upstream=False,
    limits=None,
    from_release=None,
    assembly=None,
    attachments=(),
    traces=(),
    controls=(),
    source_path=None,
    member=None,
    index=None,
    review=None,
):
    scope = Collection(limits or Limits(), index).load(path, bundles)
    variant = cas_variant.select(scope) if cas_variant is not None else None
    starts = variant["candidates"] if variant else _select(scope, output, source_revision, element, digest, from_release)
    if assembly is None:
        require(
            relation != "assembled"
            and not (attachments or traces or controls)
            and source_path is None
            and member is None,
            "assembly options require --assembly",
        )
    if destination is not None:
        destination = normalize_path(destination)
        upstream = True
    if index:
        index.project(scope.graph, destination=destination, full=assembly is not None)
    if assembly is not None:
        from .assembly import Assembly

        require(relation in (None, "assembled"), "assembly requires the assembled relation")
        relation = "assembled"
        if source_path is not None:
            require(not upstream, "use --destination for reverse assembly search")
            source_path = normalize_path(source_path)
        require(member is None or member, "empty member")
        assembly = Assembly(
            scope,
            assembly,
            attachments=attachments,
            traces=traces,
            controls=controls,
            upstream=upstream,
            source_path=source_path,
            member=member,
        )
        if review is not None:
            review.collect(assembly)
        if destination is not None:
            starts = assembly.destinations(starts, destination)
    elif destination is not None:
        require(relation in (None, "contained"), "destination requires containment")
        relation = "contained"
        members = {
            parent: child
            for parent, (_, rows) in scope.graph.members.items()
            for _, name, child in rows
            if name == destination
        }
        starts = [k for k in starts if scope.graph.outputs[k] in members]
        for key in starts:
            if members[scope.graph.outputs[key]] not in scope.graph.nodes:
                scope.gap("no-output-for-member", key, destination)
    relation = relation or "all"
    routes = Routes(scope, upstream, relation, assembly)
    routes.search(starts, destination)
    coverage = scope.coverage()
    return {
        "format_version": 1,
        "query": "sbom-release-search",
        "provenance": "manual",
        **({"assembly": assembly.report} if assembly else {}),
        "scope_sha256": scope.digest,
        "bundles": scope.bundles,
        "direction": "upstream" if upstream else "downstream",
        "relation": relation,
        "destination": destination,
        "starts": starts,
        **({"cas_variant": variant} if variant else {}),
        "outputs": scope.outputs,
        **({"build_metadata": {"format_version": 1, "builds": scope.build_metadata}} if scope.build_metadata else {}),
        "inputs": scope.inputs,
        "alternatives": {
            ref(key): node["outputs"] for key, node in scope.graph.nodes.items() if len(node["outputs"]) > 1
        },
        "matches": [
            {
                **{
                    k: scope.outputs[key][k]
                    for k in ("repository", "revision", "release", "architecture", "configuration")
                },
                "output": key,
                "paths": paths,
            }
            for key, paths in routes.matches.items()
        ],
        "coverage": coverage,
        "result": "found" if routes.matches else "no-match-in-scope" if coverage["complete"] else "unknown",
    }


def render(report):
    coverage = report["coverage"]
    lines = [
        f"Release search   {report['direction']}   {report['relation']}   {report['result']}",
        f"Collected {coverage['counts']['imported']} of {coverage['expected']} bundles",
    ]
    for bundle in report["bundles"]:
        if bundle["status"] != "imported":
            for output in bundle["outputs"]:
                lines.append(f"  {bundle['id']}:{output['id']}   {output['repository']}   {bundle['reason']}")
    lines.extend(describe_variant(report))
    for start in report["starts"]:
        row = report["outputs"][start]
        lines.append(f"Start   {start}   {row['repository']}   {row['revision'] or 'unknown'}")
    builds = report.get("build_metadata", {}).get("builds", {})
    selected = set(report["starts"])
    for match in report["matches"]:
        for path in match["paths"]:
            for hop in path:
                selected.update((hop["source"], hop["consumer"]))
    for build in sorted({report["outputs"][key]["build"] for key in selected} & builds.keys()):
        lines.extend(describe(build, builds[build]))
    assembly = report.get("assembly")
    if assembly:
        starts = set(report["starts"])
        if assembly["member"]:
            lines.append(f"Archive member   {assembly['member']!r}")
        if assembly["source_path"] or report["destination"]:
            lines.append(f"File   {assembly['source_path'] or report['destination']!r}")
        filtered = assembly["member"] or assembly["source_path"] or report["destination"]
        for pair in assembly["survival"] if not filtered else ():
            if not {pair["source"], pair["consumer"]}.intersection(starts):
                continue
            lines.append(
                f"  {pair['source']} in {pair['consumer']}   {pair['delivered']}/{pair['total']} source files   {pair['status']}"
            )
        for key, control in assembly["controls"].items():
            lines.append(
                f"  Control {key}   same inventory {control['same_inventory']}   same archive {control['same_transport']}"
            )
        for row in assembly["history"] if not filtered else ():
            if row["status"] != "delivered" and (row["source"] in starts or row["consumer"] in starts):
                target = f" by step {row['replaced_by']}" if row["replaced_by"] is not None else ""
                lines.append(
                    f"  Step {row['step']}   {row['consumer']}   {row['from']['path']!r}   {row['status']}{target}"
                )
    for match in report["matches"]:
        lines.append(
            f"{match['repository']}   {match['revision'] or 'unknown'}   {match['release']}   "
            f"{match['architecture']}   {match['configuration']}   {match['output']}"
        )
        for n, path in enumerate(match["paths"], 1):
            lines.append(f"  Route {n}")
            for hop in path:
                if "record" in hop:
                    record = assembly["history"][hop["record"]]
                    detail = f"step {record['step']} {record['operation']} {record['from']['path']!r} -> {record['to']['path']!r}"
                    for item in record.get("members", ()):
                        if not assembly["member"] or assembly["member"] == item["member"]:
                            detail += f"  {item['member']!r} ({item['status']})"
                    for item in record.get("transforms", ()):
                        detail += "  " + item["kind"]
                    if "trace" in record:
                        detail += f"  read in action {record['trace']['action']}"
                    for item in record.get("requirements", ()):
                        detail += f"  required by {item['consumer']!r} under {item['root']!r}"
                elif "input" in hop:
                    row = report["inputs"][hop["input"]]
                    location = row["declaration"] + (f":{row['line']}" if "line" in row else "")
                    detail = f"{row.get('kind', 'input')} {location}   {', '.join(hop['relations'])}"
                else:
                    witness = hop["verified_input"]
                    basis = f"verified import {witness}" if witness else "bytes only"
                    detail = f"contains bytes at {hop['path']!r}   {basis}"
                lines.append(f"    {hop['consumer']}   {detail}   {hop['source']}")
    for origins in report["alternatives"].values():
        lines.append("Same bytes, possible origins   " + ", ".join(origins))
    for gap in coverage["gaps"]:
        location = "   " + repr(gap["path"]) if gap["path"] else ""
        lines.append(f"  {gap['reason']}   {gap['record']}{location}")
    if not coverage["complete"]:
        lines.append(
            f"Partial coverage. Missing routes remain unknown. Additional gaps omitted: {coverage['omitted']}"
        )
    if assembly:
        lines.append("Assembly paths rely on the supplied packaging plan and verified inputs.")
    else:
        lines.append(
            "Imports refer to builds. Containment identifies bytes. Producer and staging mappings are manual."
        )
    return "\n".join(lines)

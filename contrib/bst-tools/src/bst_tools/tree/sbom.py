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
"""Offline final image inventory and evidence for static and dynamic dependencies."""

import hashlib
import json
import posixpath
import re
from collections import Counter, defaultdict, deque
from graphlib import CycleError, TopologicalSorter

from bst_tools.artifacts import Artifact
from bst_tools.core.json_input import Budget, document
from bst_tools.core.paths import normalize_path
from bst_tools.elf.analysis import analyze_image

from .link_map import contributions, digest
from .link_script import match_dynamic
from .trace import replay


def inventory(archive):
    files = {}
    for name, entry in sorted(archive.entries.items()):
        if entry["type"] == "directory":
            continue
        path = normalize_path(name)
        files[path] = {"path": path, **entry}
    return files


def _text(value):
    if not isinstance(value, str) or not value or "\0" in value:
        raise ValueError("Invalid bst-elf identifier")
    return value


def _rows(data, field):
    values = data.get(field)
    if not isinstance(values, list) or not all(isinstance(v, dict) for v in values):
        raise ValueError(f"Invalid bst-elf {field}")
    return values


def _strings(values):
    if not isinstance(values, list):
        raise TypeError("Expected a bst-elf string list")
    return [_text(value) for value in values]


def _provider(candidate, index, files, searched):
    record = index[_text(candidate["id"])]
    if (candidate["owner"], candidate["path"]) != (record["owner"], record["path"]):
        raise ValueError("Conflicting bst-elf candidate identity")
    links = []
    for link in _strings(candidate["links"]):
        owner, sep, name = link.rpartition("::")
        if not sep or owner != record["owner"]:
            raise ValueError("Missing or conflicting image link")
        links.append(name)
    check_provider(files, searched, links, record["path"])
    return {"path": record["path"], "links": links}


def check_provider(files, searched, links, provider):
    path = searched[-1]
    for name in links:
        entry = files.get(name, {})
        if entry.get("type") not in ("symlink", "hardlink"):
            raise ValueError("Missing or conflicting image link")
        if path != name and not path.startswith(name + "/"):
            raise ValueError("Broken bst-elf link chain")
        target = entry["target"]
        if entry["type"] == "symlink" and not target.startswith("/"):
            target = name.rsplit("/", 1)[0] + "/" + target
        # Resolve only in the virtual image, never on the host.
        path = posixpath.normpath("/" + target.lstrip("/") + path[len(name) :])
    if path != provider:
        raise ValueError("bst-elf candidate no longer matches the image")


def check_elf_header(profile, coverage):
    if not isinstance(profile, dict) or not isinstance(coverage, dict) or type(coverage.get("complete")) is not bool:
        raise ValueError("Invalid bst-elf profile or coverage")
    version = profile.get("format_version", 1)
    if type(version) is not int or version != 1:
        raise ValueError("Unsupported embedded loader profile version")
    for field in ("selected", "inspected"):
        if field in coverage and (type(coverage[field]) is not int or coverage[field] < 0):
            raise ValueError(f"Invalid bst-elf coverage.{field}")
    for field in ("errors", "missing", "skipped"):
        if field in coverage and not isinstance(coverage[field], list):
            raise ValueError(f"Invalid bst-elf coverage.{field}")
    if coverage["complete"] and (coverage.get("errors") or coverage.get("missing")):
        raise ValueError("Conflicting bst-elf coverage")


def elf_evidence(files, data):
    """Use one final image report. Keep resolution contexts scoped to their original roots."""
    if (
        not isinstance(data, dict)
        or type(data.get("format_version")) is not int
        or data["format_version"] != 1
        or data.get("query") != "elf-dependencies"
    ):
        raise ValueError("Expected a bst-elf v1 JSON report")
    check_elf_header(data.get("profile"), data.get("coverage"))

    index = {}
    owners = set()
    for entry in _rows(data, "files"):
        owner, path, key = (_text(entry[field]) for field in ("owner", "path", "id"))
        actual = files.get(path)
        if (
            key in index
            or key != owner + "::" + path
            or not actual
            or actual["type"] != "file"
            or not actual.get("elf")
            or actual["sha256"] != entry["sha256"]
        ):
            raise ValueError(f"Duplicate or mismatched bst-elf file: {path}")
        meta = entry["elf"]
        if not isinstance(meta, dict):
            raise TypeError("Invalid bst-elf metadata")
        _strings(meta["needed"])
        actual["owner"] = owner
        actual["metadata"] = meta
        index[key] = entry
        owners.add(owner)
    if len(owners) > 1:
        raise ValueError("Run bst-elf on a single final image archive")

    if data["coverage"]["complete"] and any(
        item.get("elf") and item["type"] == "file" and "metadata" not in item for item in files.values()
    ):
        raise ValueError("Complete bst-elf report omits ELF files from the image")

    contexts = set()
    roots = set()
    requirements = []
    for context in _rows(data, "contexts"):
        root = index[_text(context["root"])]["path"]
        record = index[_text(context["file"])]
        path = record["path"]
        inherited = _strings(context["inherited_rpath"])
        identity = root, path, tuple(inherited)
        if identity in contexts:
            raise ValueError("Duplicate bst-elf context")
        contexts.add(identity)
        if root == path and not inherited:
            roots.add(root)
        expected = Counter(("needed", n) for n in record["elf"]["needed"])
        interpreter = record["elf"].get("interpreter")
        if interpreter:
            expected["interpreter", _text(interpreter)] += 1
        for dep in _rows(context, "dependencies"):
            kind, name = _text(dep["kind"]), _text(dep["needed"])
            status = dep["status"]
            expected[kind, name] -= 1
            if (
                dep["from"] != record["id"]
                or expected[kind, name] < 0
                or status not in ("resolved", "ambiguous", "incompatible", "unsupported", "missing")
            ):
                raise ValueError("Invalid bst-elf requirement")
            searched = _strings(dep["searched"])
            candidates = _rows(dep, "candidates")
            if status == "resolved" and (len(candidates) != 1 or not searched):
                raise ValueError("Expected exactly one resolved ELF provider")
            requirements.append(
                {
                    "root": root,
                    "consumer": path,
                    "inherited_rpath": inherited,
                    "kind": kind,
                    "needed": name,
                    "status": status,
                    "searched": searched,
                    "candidates": [_provider(c, index, files, searched) for c in candidates],
                }
            )
        if any(expected.values()) and data["coverage"]["complete"]:
            raise ValueError("Incomplete bst-elf requirements for " + path)
    if any(root not in roots for root, _, _ in contexts):
        raise ValueError("Missing bst-elf root context")
    return requirements, roots, data["profile"], data["coverage"]


def transform_graph(operations):
    """Deduplicate identical declarations. A shared output does not identify its source."""
    sources = defaultdict(set)
    for kind, before, after in operations:
        if kind not in ("strip", "objcopy"):
            raise ValueError("Expected strip or objcopy transformation")
        if before != after:
            sources[after].add((before, kind))
    try:
        TopologicalSorter({k: {before for before, _ in rows} for k, rows in sources.items()}).prepare()
    except CycleError as exc:
        raise ValueError("Transformation cycle") from exc
    return [
        {"kind": kind, "before": before, "after": after, "status": "ambiguous" if len(rows) > 1 else "matched"}
        for after, rows in sorted(sources.items())
        for before, kind in sorted(rows)
    ]


def _dependencies(requirements):
    """Do not combine incompatible resolutions across roots or inherited search paths."""
    grouped = defaultdict(list)
    for row in requirements:
        grouped[row["root"], row["consumer"], row["kind"], row["needed"]].append(row)
    for rows in grouped.values():
        paths = {r["candidates"][0]["path"] if r["status"] == "resolved" else None for r in rows}
        if len(paths) > 1:
            for row in rows:
                if row["status"] == "resolved":
                    row["status"] = "context-dependent"
    return sorted(requirements, key=lambda r: (r["root"], r["consumer"], r["inherited_rpath"], r["kind"], r["needed"]))


def _select(files, requirements, members, transforms, provider, filename, *, alternatives=False):
    """Walk backwards from each requested root. Only its own ELF contexts can supply hops."""
    incoming = defaultdict(list)
    for i, row in enumerate(members):
        if row["status"] == "matched":
            incoming[row["output_sha256"]].append(("member", i, row["archive_sha256"]))
    for i, row in enumerate(transforms):
        if row.get("status") == "ambiguous" and not alternatives:
            continue
        incoming[row["after"]].append(("transform", i, row["before"]))
    dynamic = defaultdict(list)
    for i, row in enumerate(requirements):
        if row["status"] == "resolved":
            dynamic[row["root"], row["consumer"]].append(("requirement", i, row["candidates"][0]["path"]))

    if filename is not None and filename not in files:
        raise ValueError("No such image file: " + filename)
    matches = []
    for root in [filename] if filename else files:
        if "sha256" not in files[root]:
            if filename:
                matches.append({"path": root, "edges": []})
            continue
        queue = deque([root])
        parents = {root: None}
        edges = []
        while queue:
            current = queue.popleft()
            if current == provider:
                break
            if current in files:
                choices = [("image", current, files[current]["sha256"]), *dynamic.get((root, current), ())]
            else:
                choices = incoming.get(current, ())
            for kind, ref, origin in choices:
                edge = {"kind": kind, "ref": ref, "from": origin, "to": current}
                edges.append(edge)
                if origin not in parents:
                    parents[origin] = edge
                    queue.append(origin)
        if provider:
            if provider not in parents:
                continue
            edges = []
            node = provider
            while parents[node] is not None:
                edges.append(parents[node])
                node = parents[node]["to"]
        matches.append({"path": root, "edges": edges})
    return matches


def select(report, files, provider, filename):
    args = (files, report["requirements"], report["members"], report["transforms"], provider, filename)
    matches = _select(*args)
    result = {"provider": provider, "file": filename, "matches": matches, "possible": []}
    if any(row.get("status") == "ambiguous" for row in report["transforms"]):
        confirmed = {item["path"] for item in matches}
        for item in _select(*args, alternatives=True):
            if provider and item["path"] in confirmed:
                continue
            if any(
                edge["kind"] == "transform" and report["transforms"][edge["ref"]].get("status") == "ambiguous"
                for edge in item["edges"]
            ):
                result["possible"].append(item)
    return result


def _trace(stream, consumer, members):
    # A path-level witness is separate from the caller's archive-to-digest binding.
    trace = replay(stream, element=consumer)
    archives = {member["archive"] for member in members}
    attempts = []
    for row in trace["attempts"]:
        opens = [event for event in row["inputs"] if event["operation"] == "openat" and event["path"] in archives]
        attempts.append(
            {
                **{k: row[k] for k in ("attempt", "key", "digest", "status", "gaps", "coverage")},
                "opens": opens,
            }
        )
    return {
        "consumer": consumer,
        "run_id": trace["run_id"],
        "exit_code": trace["exit_code"],
        "dropped": trace["dropped"],
        "attempts": attempts,
    }


def inventory_entry(row):
    """Only properties of shipped bytes and paths contribute to the inventory."""
    return {k: v for k, v in row.items() if k not in ("metadata", "owner", "sha1")}


def inventory_digest(entries):
    manifest = hashlib.sha256()
    for entry in entries:
        manifest.update(json.dumps(inventory_entry(entry), sort_keys=True, separators=(",", ":")).encode() + b"\n")
    return manifest.hexdigest()


def coverage_counts(report):
    """Use the same definitions during capture and import, including early v1."""
    counts = {
        "unresolved": sum(r["status"] != "resolved" for r in report["requirements"]),
        "unmatched_members": sum(r["status"] != "matched" for r in report["members"]),
        "ambiguous_outputs": len({r["after"] for r in report["transforms"] if r["status"] == "ambiguous"}),
    }
    # Missing optional tables are unknown, not evidence for zero gaps.
    if "lto" in report:
        counts["lto_gaps"] = sum(r["status"] != "emitted" for r in report["lto"])
    if "scripts" in report:
        counts["script_gaps"] = sum(
            i["status"] not in ("matched", "resolved") for r in report["scripts"] for i in r["inputs"]
        )
    return counts


def analyze(
    image,
    *,
    elf=None,
    elf_options=None,
    elf_owner="image.bst",
    links=(),
    archives=(),
    lto=(),
    scripts=(),
    transforms=(),
    provider=None,
    filename=None,
    trace=None,
    consumer=None,
    include_sha1=False,
    budget=None,
):
    if (trace is not None) != bool(consumer) or (trace is not None and len(links) != 1):
        raise ValueError("Trace witnesses require --trace, --consumer and exactly one --link")
    if provider is not None and (not re.fullmatch("[0-9a-f]{64}", provider) or filename is not None):
        raise ValueError("Supply one lowercase SHA-256 digest or one image path")
    if filename is not None:
        filename = normalize_path(filename)
    if elf is not None and elf_options is not None:
        raise ValueError("Choose either --analyze-elf or --elf")
    budget = budget or Budget()
    artifact = Artifact.from_archive(image, elf_owner, include_sha1=include_sha1)
    files = inventory(artifact)
    requirements, roots, profile, coverage = [], set(), None, None
    if elf is not None or elf_options is not None:
        try:
            data = document(elf, budget) if elf is not None else analyze_image(artifact, **elf_options)
            requirements, roots, profile, coverage = elf_evidence(files, data)
        except (KeyError, TypeError, IndexError, RecursionError) as exc:
            raise ValueError("Malformed bst-elf evidence") from exc
    del artifact  # Release tar member offsets before loading link maps and traces.
    requirements = _dependencies(requirements)
    members, evidence = contributions(links, archives, lto, scripts, budget=budget)
    transformations = transform_graph((kind, digest(src), digest(dst)) for kind, src, dst in transforms)
    match_dynamic(evidence["scripts"], requirements, files, transformations)
    missing = sorted(path for path, e in files.items() if e.get("elf") and e["type"] == "file" and path not in roots)
    result = {
        "format_version": 1,
        "query": "sbom",
        "inventory_sha256": inventory_digest(files.values()),
        "files": list(files.values()),
        "profile": profile,
        "requirements": requirements,
        "members": members,
        "transforms": transformations,
        **evidence,
        "coverage": {"elf": coverage, "unaudited": missing},
    }
    result["coverage"].update(coverage_counts(result))
    if trace is not None:
        result["trace"] = _trace(trace, consumer, members)
    if provider is not None or filename is not None:
        result["selection"] = select(result, files, provider, filename)
    return result

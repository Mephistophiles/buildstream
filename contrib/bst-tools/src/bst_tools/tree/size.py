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
"""Logical artifact/closure sizes with explicit content-unique and root-exclusive metrics."""

import json
import threading
from collections import Counter, defaultdict

from bst_tools import artifacts
from bst_tools.core.archive import FILE_KINDS
from bst_tools.core.cli import positive_int
from bst_tools.core.process import CliRunner
from bst_tools.core.project import Project
from bst_tools.core.runtime import resolve_bst

from .adapter import capture
from .cli_common import command, project_arguments
from .model import Graph, read_snapshot
from .size_evidence import SKIPPED
from .size_export import exporting, read_export, verified_inputs
from .traversal import reachable, steps


def configure_parser(p):
    p.description = "Measure artifact files and dependency closures from tar or local CAS. Live checkout may fetch artifacts."
    p.add_argument("targets", nargs="*", metavar="TARGET")
    p.add_argument("--scope", choices=("all", "run", "build"), default="run")
    p.add_argument(
        "--archive",
        nargs=2,
        action="append",
        default=[],
        metavar=("ELEMENT", "TAR"),
        help="Offline archive; repeatable, optionally mapped through --snapshot",
    )
    p.add_argument("--export-dir", metavar="DIR", help="Save live checkout tars and manifest.json in a new directory")
    p.add_argument("--export-manifest", metavar="FILE", help="Verify a trusted export and sibling tars against --snapshot")
    p.add_argument("--snapshot", help="Graph for offline archive inputs; no live project arguments allowed")
    p.add_argument(
        "--check-max",
        type=positive_int,
        metavar="BYTES",
        help="Exit 1 if complete total logical file bytes exceed this budget",
    )
    project_arguments(p)
    artifacts.cas_arguments(p)


class _Metrics:
    """Accumulate one set of elements, with reversible updates for shared chains."""

    def __init__(self, manifests, skipped):
        self.manifests = manifests
        self.skipped = skipped
        self.absent = set()
        self.copies = Counter()
        self.count = self.total = self.unique = 0

    def update(self, name, delta=1):
        if name in self.skipped:
            return
        if name not in self.manifests:
            if delta > 0:
                self.absent.add(name)
            else:
                self.absent.remove(name)
            return
        for entry in self.manifests[name].values():
            if entry["type"] not in FILE_KINDS:
                continue
            size, digest = entry["size"], entry["sha256"]
            self.count += delta
            self.total += delta * size
            if digest not in self.copies:
                self.unique += size
            self.copies[digest] += delta
            if not self.copies[digest]:
                self.unique -= size
                del self.copies[digest]

    def result(self):
        return {
            "file_bytes": None if self.absent else self.total,
            "known_file_bytes": self.total,
            "content_unique_bytes": None if self.absent else self.unique,
            "known_content_unique_bytes": self.unique,
            "regular_file_paths": self.count,
            "missing": sorted(self.absent),
        }


def _membership(adjacency, targets, scope):
    """Return exclusive elements by target and all reachable traversal states."""
    # Finish one root before starting the next. A state already reached by
    # two distinct roots has only shared descendants. Expand it at most twice.
    owners = {}
    for root in targets:
        pending = [(root, scope)]
        while pending:
            state = pending.pop()
            if state in owners and owners[state] in (root, None):
                continue
            owners[state] = None if state in owners else root
            pending.extend(child for child, _ in steps(adjacency, state))

    # A build root may also occur in runtime phase. Merge the two labels
    # only after traversal, since their outgoing edges differ.
    elements = {}
    for (name, _), owner in owners.items():
        if elements.setdefault(name, owner) != owner:
            elements[name] = None
    exclusive = {root: [] for root in targets}
    for name, owner in elements.items():
        if owner is not None:
            exclusive[owner].append(name)
    return exclusive, set(owners)


def _chain_metrics(adjacency, states, starts, metrics):
    """Walk backward from leaves through states with just one dependency.

    Each active path is a complete closure. Undo the latest addition before
    visiting a sibling so that trees with a common tail share its file work.
    Branching states, cycles and their ancestors never enter this walk.
    """
    parents = defaultdict(list)
    pending = []
    for state in states:
        children = steps(adjacency, state)
        first = next(children, None)
        if first is None:
            pending.append((state, False))
        elif next(children, None) is None:
            parents[first[0]].append(state)

    results = {}
    active = set()
    while pending:
        state, leaving = pending.pop()
        name, _ = state
        if leaving:
            active.remove(name)
            metrics.update(name, -1)
            continue
        # A build root revisited via a runtime edge counts once. Its build
        # state has no predecessors, so no additional unwind is needed.
        if name not in active:
            metrics.update(name)
            active.add(name)
            pending.append((state, True))
        if starts[name] == state:
            results[name] = metrics.result()
        pending.extend((parent, False) for parent in parents.get(state, ()))
    return results


def size_report(graph, manifests, errors=()):
    skipped = {n for n, v in graph.nodes.items() if v["kind"] in SKIPPED}

    def metrics(names):
        values = _Metrics(manifests, skipped)
        for name in names:
            values.update(name)
        return values.result()

    adjacency = graph.adjacency()
    targets = set(graph.targets)
    exclusive, states = _membership(adjacency, targets, graph.scope)
    starts = {
        name: (name, "run" if graph.scope == "build" and name not in targets else graph.scope) for name in graph.nodes
    }
    # An unscoped snapshot can contain elements outside the requested roots.
    states.update(starts.values())
    closures = _chain_metrics(adjacency, states, starts, _Metrics(manifests, skipped))
    rows = []
    for name in sorted(graph.nodes):
        if name not in closures:
            # General graphs need exact deduplication. Retain only the metrics
            # for the report, releasing each traversal before the next one.
            closures[name] = metrics(reachable(adjacency, *starts[name]))
        rows.append(
            {
                "element": name,
                "kind": graph.nodes[name]["kind"],
                "key": graph.nodes[name]["key"],
                "own": metrics([name]),
                "closure": closures[name],
            }
        )
    roots = [
        {"element": root, "closure": closures[root], "exclusive": metrics(exclusive[root])} for root in sorted(targets)
    ]
    total = metrics(graph.nodes)
    missing = total["missing"]
    return {
        "format_version": 1,
        "query": "size",
        "scope": graph.scope,
        "total": total,
        "roots": roots,
        "elements": rows,
        "coverage": {
            "complete": not missing and not errors,
            "missing": missing,
            "errors": list(errors),
            "skipped": sorted(skipped),
        },
        "notes": [
            "Logical file bytes count regular and hardlink paths; symlink bodies, directories and archive headers are excluded.",
            "Content-unique bytes deduplicate full-file SHA-256, not CAS chunks, compressed data or installed filesystem blocks.",
            "Closures follow the selected visible graph. Root-exclusive sizes exclude elements reachable from other requested roots.",
            "No staging winner, split-rule result, integration effect or reclaimable CAS disk space is inferred.",
        ],
    }


def render_size(report):
    def size(value):
        return "unknown" if value is None else str(value) + " B"

    lines = [
        "Logical artifact files: " + size(report["total"]["file_bytes"]),
        "Unique file content: " + size(report["total"]["content_unique_bytes"]),
    ]
    for root in report["roots"]:
        lines.append(
            root["element"]
            + ": closure "
            + size(root["closure"]["file_bytes"])
            + ", exclusive "
            + size(root["exclusive"]["file_bytes"])
        )
    lines += ["", "Element | own bytes | closure bytes"]
    for row in sorted(report["elements"], key=lambda r: (-(r["own"]["known_file_bytes"]), r["element"])):
        lines.append(
            row["element"] + " | " + size(row["own"]["file_bytes"]) + " | " + size(row["closure"]["file_bytes"])
        )
    if not report["coverage"]["complete"]:
        lines.append("INCOMPLETE: known file bytes " + str(report["total"]["known_file_bytes"]))
        lines.append("Missing: " + ", ".join(report["coverage"]["missing"]))
        for error in report["coverage"]["errors"]:
            lines.append("Error: " + str(error))
    lines.append(report["notes"][1])
    return "\n".join(lines)


def _run_size(args, cas, destination):
    if args.export_manifest is not None and (not args.export_manifest or not args.snapshot or args.archive):
        raise ValueError("--export-manifest requires --snapshot without --archive")
    if args.archive and (args.targets or args.directory or args.option):
        raise ValueError("--archive cannot be combined with live project arguments")
    if args.snapshot and (not (args.archive or args.export_manifest) or args.targets or args.directory or args.option):
        raise ValueError("--snapshot requires offline --archive or --export-manifest inputs only")
    archives = artifacts.archive_inputs(args.archive)
    runner = CliRunner(args.timeout, args.output_limit)
    cancelled = threading.Event()
    try:
        project = None
        if args.snapshot:
            graph = read_snapshot(args.snapshot, level="graph")
        elif args.archive:
            graph = Graph(
                sorted(archives),
                {n: {"kind": "import", "key": None, "source_info": None, "workspace": False} for n in archives},
                {},
                {"offline": True},
            )
        else:
            if not args.targets:
                raise ValueError("size requires targets or --archive inputs")
            runtime = resolve_bst()
            graph = capture(args.targets, args.directory, args.option, run=runner, runtime=runtime)
            project = Project(args.directory, args.option, run=lambda argv: runner(argv).stdout, runtime=runtime)
        unknown = set(archives) - graph.nodes.keys()
        if unknown:
            raise ValueError("Archive elements absent from selected graph: " + ", ".join(sorted(unknown)))
        graph = graph.scoped(args.scope)
        manifests = {}
        errors = []
        keys = {
            name: node["key"] for name, node in graph.nodes.items()
            if node["kind"] not in SKIPPED and (not archives or name in archives)
        }
        checkout = not args.snapshot and not archives and cas is None
        if args.export_manifest:
            measurements = read_export(args.export_manifest, keys)
            results = verified_inputs(args.export_manifest, measurements, cancelled)
        else:
            measurements = {}
            results = artifacts.read_many(
                keys, project=project, index=cas, archives=archives or None, export=checkout,
                runner=runner.runner if checkout else None, timeout=args.timeout, limit=args.output_limit, cancelled=cancelled,
            )
        for result in results:
            name = result.name
            if result.error is not None:
                errors.append({"element": name, "message": result.error})
                continue
            artifact = result.artifact
            if destination is not None:
                destination.add(artifact, name, keys[name])
            provider = artifact.provider
            if provider.source != "archive":
                record = {"source": provider.source, "element": provider.element, "key": provider.key}
                if provider.tree:
                    record["tree"] = provider.tree
                measurements[name] = record
            elif not args.export_manifest:
                measurements[name] = {"source": "archive"}
            manifests[name] = artifact.entries
        report = size_report(graph, manifests, errors)
        for row in report["elements"]:
            name = row["element"]
            if name in manifests:
                row["measurement"] = measurements[name]
            else:
                row["measurement"] = {"source": "skipped" if row["kind"] in SKIPPED else "missing"}
        report["coverage"]["may_fetch"] = checkout
        if destination is not None and report["coverage"]["complete"]:
            destination.publish()
        if cas is not None:
            report["coverage"]["cas_index"] = cas.stats()
        print(
            json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True)
            if args.format == "json"
            else render_size(report)
        )
        if not report["coverage"]["complete"]:
            return 2
        return 1 if args.check_max is not None and report["total"]["file_bytes"] > args.check_max else 0
    finally:
        cancelled.set()
        runner.cancel()


def run_size(args):
    offline = bool(args.archive or args.export_manifest is not None)
    if args.export_dir is not None and (offline or args.snapshot or artifacts.cas_options(args)):
        raise ValueError("--export-dir requires live checkout without CAS or offline inputs")
    with artifacts.cas_context(args, offline=offline) as cas, exporting(args.export_dir) as destination:
        return _run_size(args, cas, destination)


def main(argv=None):
    return command("bst-du", configure_parser, run_size, argv, intermixed=True)

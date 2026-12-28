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
"""Read-only policy checks for resolved BuildStream dependency graphs."""

import json
import sys
from collections import deque
from fnmatch import fnmatchcase
from pathlib import Path

from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError

from .adapter import capture
from .cli_common import command, project_arguments
from .input_diff import location
from .model import Graph, read_snapshot
from .semantic import SCOPES
from .traversal import components, path_to, walk

TYPES = {
    "forbidden-dependency": {"match", "exclude", "direct", "scope"},
    "runtime-tool": {"match", "exclude"},
    "cycle": set(),
    "redundant-dependency": {"match", "exclude"},
}
DEFAULT_POLICY = {
    "version": 1,
    "rules": [{"id": "cycles", "type": "cycle"}, {"id": "redundant", "type": "redundant-dependency"}],
}


def policy(path=None):
    data = DEFAULT_POLICY
    if path is not None:
        try:
            data = YAML(typ="safe", pure=True).load(Path(path).read_text(encoding="utf-8"))
        except (YAMLError, RecursionError) as exc:
            raise ValueError(f"Invalid lint policy {path}: {exc}") from exc
    if (
        not isinstance(data, dict)
        or set(data) != {"version", "rules"}
        or type(data["version"]) is not int
        or data["version"] != 1
    ):
        raise ValueError("Expected a policy with version: 1 and rules")
    if not isinstance(data["rules"], list) or not data["rules"]:
        raise ValueError("rules must be a nonempty list")
    ids = set()
    rules = []
    for number, raw in enumerate(data["rules"], 1):
        if not isinstance(raw, dict) or not raw:
            raise ValueError(f"Expected a mapping for rule {number}")
        name, kind = raw.get("id"), raw.get("type")
        if not isinstance(name, str) or not name.strip() or name in ids:
            raise ValueError(f"Missing, invalid or duplicate id for rule {number}")
        ids.add(name)
        if not isinstance(kind, str) or kind not in TYPES:
            raise ValueError(f"{name}: unknown rule type {kind!r}")
        extra = raw.keys() - TYPES[kind] - {"id", "type", "severity", "targets"}
        if extra:
            raise ValueError(f"{name}: unknown fields {sorted(map(str, extra))}")
        if kind in ("forbidden-dependency", "runtime-tool") and "match" not in raw:
            raise ValueError(f"{name}: match is required")
        for field in ("targets", "match", "exclude"):
            values = raw.get(field, ["*"])
            if not isinstance(values, list) or not values or not all(isinstance(v, str) and v.strip() for v in values):
                raise ValueError(f"{name}: {field} must be a nonempty list of patterns")
        severity = raw.get("severity", "warning" if kind == "redundant-dependency" else "error")
        if (
            severity not in ("warning", "error")
            or raw.get("scope", "all") not in SCOPES
            or type(raw.get("direct", False)) is not bool
        ):
            raise ValueError(f"{name}: invalid severity, scope or direct flag")
        rules.append(dict(raw, severity=severity))
    return rules


def matches(name, patterns):
    return any(fnmatchcase(name, pattern) for pattern in patterns)


def cycles(adjacency, names):
    """Return one actual cycle per reachable cyclic component, including self loops."""
    names = sorted(names)
    ids = {name: i for i, name in enumerate(names)}
    forward, reverse = [[] for _ in names], [[] for _ in names]
    for i, parent in enumerate(names):
        for child, _ in adjacency[parent]:
            j = ids[child]
            forward[i].append(j)
            reverse[j].append(i)
    group_of, groups = components(forward, reverse)
    for group in groups:
        start = min(group)
        if len(group) == 1 and start not in forward[start]:
            continue
        # Walk backwards to find a path from a successor back to start.
        parents = {start: None}
        queue = deque([start])
        while queue:
            current = queue.popleft()
            if start in reverse[current]:
                path = [names[start]]
                while current is not None:
                    path.append(names[current])
                    current = parents[current]
                yield path
                break
            for predecessor in reverse[current]:
                if predecessor not in parents and group_of[predecessor] == group_of[start]:
                    parents[predecessor] = current
                    queue.append(predecessor)


def alternatives(adjacency, parent, role, *, positions=None):
    """Find a path avoiding each direct edge, preserving its root-relative role."""
    seeds = [n for n, kinds in adjacency[parent] if role in kinds and n != parent]
    if len(seeds) < 2:
        return
    # On a DAG, no path beyond the last direct dependency can return to
    # another seed. This avoids repeatedly scanning the rest of a deep graph.
    last = max(positions[n] for n in seeds) if positions is not None else None
    # Two distinct first hops suffice. At most one is the edge to exclude.
    parents = {n: {n: None} for n in seeds}
    pending = deque((n, n) for n in seeds)
    while pending:
        node, first = pending.popleft()
        if positions is not None and positions[node] >= last:
            continue
        for child, kinds in adjacency[node]:
            if child == parent or "run" not in kinds:
                continue
            ways = parents.setdefault(child, {})
            if first in ways or len(ways) == 2:
                continue
            ways[first] = node
            if child in ways and ways[child] is None:
                path = [child]
                while path[-1] != first:
                    path.append(parents[path[-1]][first])
                yield [parent, *reversed(path)]
            pending.append((child, first))


def check(graph, rules, targets=None, fail_on="error"):
    roots = sorted(set(graph.targets if targets is None else targets))
    missing = set(roots) - graph.nodes.keys()
    if missing or not roots:
        raise ValueError("Unknown or empty lint target selection: " + ", ".join(sorted(missing)))
    adjacency = graph.adjacency()
    findings = []
    applied = {rule["id"]: [] for rule in rules}

    def emit(rule, target, scope, path, **fields):
        parent, child = path[-2:]
        if rule["type"] == "redundant-dependency":
            parent = path[0]
        origin = (graph.provenance or {}).get(parent, {}).get("dependency_origins", {}).get(child)
        findings.append(
            {
                "id": rule["id"],
                "type": rule["type"],
                "severity": rule["severity"],
                "target": target,
                "scope": scope,
                "path": path,
                "from": parent,
                "to": child,
                "types": sorted(graph.edges[parent, child]),
                "origin": origin,
                **fields,
            }
        )

    for root in roots:
        views = {}
        for rule in rules:
            if not matches(root, rule.get("targets", ["*"])):
                continue
            applied[rule["id"]].append(root)
            kind = rule["type"]
            scope = "run" if kind == "runtime-tool" else rule.get("scope", "all")
            if scope not in views:
                parents = walk(adjacency, [root], scope)
                views[scope] = parents, sorted({n for n, _ in parents})
            parents, names = views[scope]

            def selected(name, rule=rule):
                return matches(name, rule.get("match", ["*"])) and not matches(name, rule.get("exclude", ()))

            if kind == "cycle":
                for path in cycles(adjacency, names):
                    emit(rule, root, scope, path, access_path=path_to(parents, path[0], scope))
            elif kind == "redundant-dependency":
                for parent in names:
                    if len(adjacency[parent]) < 2:
                        continue
                    for role in ("build", "run"):
                        for path in alternatives(adjacency, parent, role):
                            if selected(path[-1]):
                                emit(rule, root, role, path, access_path=path_to(parents, parent, "all"))
            else:
                candidates = names
                if rule.get("direct"):
                    candidates = [child for child, types in adjacency[root] if scope == "all" or scope in types]
                for name in candidates:
                    if name != root and selected(name):
                        emit(rule, root, scope, path_to(parents, name, scope))

    findings.sort(key=lambda f: (f["target"], f["id"], f["from"], f["to"], f["scope"]))
    summary = {level: sum(f["severity"] == level for f in findings) for level in ("error", "warning")}
    failed = fail_on != "never" and (summary["error"] > 0 or (fail_on == "warning" and summary["warning"] > 0))
    return {
        "format_version": 1,
        "query": "lint",
        "targets": roots,
        "applied": applied,
        "fail_on": fail_on,
        "failed": failed,
        "summary": summary,
        "findings": findings,
    }


def render(report):
    lines = []
    for item in report["findings"]:
        source = " at " + location(item["origin"]) if item["origin"] else ""
        path = " -> ".join(item["path"])
        if item["type"] == "redundant-dependency":
            path = (
                f"Review {item['from']} -> {item['to']}. Alternative: {path}. "
                "Check dependency configuration before removing the edge."
            )
        lines.append(f"{item['severity']} [{item['id']}] {item['target']} ({item['scope']}) {path}{source}")
    for name, targets in report["applied"].items():
        if not targets:
            lines.append(f"Note: no selected target matched rule {name}")
    summary = report["summary"]
    lines.append(f"{summary['error']} errors, {summary['warning']} warnings")
    return "\n".join(lines)


def configure(parser):
    parser.description = (
        "Check dependency policies without editing the project. Default checks: cycles and redundant edges."
    )
    parser.add_argument("targets", nargs="*", metavar="TARGET")
    parser.add_argument("--target", action="append", default=[], help="Select an exact graph root (repeatable)")
    parser.add_argument("--snapshot", metavar="FILE", help="Read a saved graph (- for stdin)")
    parser.add_argument("--config", metavar="FILE", help="Versioned YAML or JSON policy replacing the default checks")
    parser.add_argument(
        "--fail-on", choices=("error", "warning", "never"), default="error", help="Exit 1 threshold (default: error)"
    )
    project_arguments(parser)


def run(args):
    rules = policy(args.config)
    roots = args.targets + args.target
    if args.snapshot:
        if args.directory or args.option:
            raise ValueError("Offline snapshots cannot use -C or project options")
        graph = Graph.from_dict(json.load(sys.stdin)) if args.snapshot == "-" else read_snapshot(args.snapshot)
        result = check(graph, rules, roots or None, args.fail_on)
    else:
        if not roots:
            raise ValueError("Supply at least one live target or --snapshot")
        graph = capture(
            list(dict.fromkeys(roots)),
            args.directory,
            args.option,
            timeout=args.timeout,
            output_limit=args.output_limit,
        )
        result = check(graph, rules, fail_on=args.fail_on)
    print(
        json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) if args.format == "json" else render(result)
    )
    return int(result["failed"])


def main(argv=None):
    return command("bst-lint", configure, run, argv, intermixed=True)

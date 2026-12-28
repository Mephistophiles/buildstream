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
from collections import Counter, deque
from fnmatch import fnmatchcase
from itertools import pairwise
from pathlib import Path

from bst_tools_core.cli import positive_int
from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError

from . import lint_usage
from .adapter import capture
from .build_history import check_history, read_history
from .cli_common import command, project_arguments
from .context import compare_context, require_context
from .input_diff import location
from .lint_metrics import METRICS, compare_metrics, read_sizes, validate_budget
from .model import read_snapshot
from .semantic import SCOPES
from .traversal import components, path_to, walk
from .usage_review import streams

TYPES = {
    **METRICS,
    lint_usage.RULE: {"match", "exclude"},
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
        if kind in METRICS:
            validate_budget(raw)
        for field in ("targets", "match", "exclude"):
            values = raw.get(field, ["*"])
            if not isinstance(values, list) or not values or not all(isinstance(v, str) and v.strip() for v in values):
                raise ValueError(f"{name}: {field} must be a nonempty list of patterns")
        severity = raw.get("severity", "warning" if kind in ("redundant-dependency", lint_usage.RULE) else "error")
        if kind == lint_usage.RULE and severity != "warning":
            raise ValueError(f"{name}: trace findings are advisory and require severity warning")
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


def cycles(adjacency, names, known=None):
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
        # Prefer an edge newly involved in a cycle, even inside an existing component.
        internal = {(names[i], names[j]) for i in group for j in forward[i] if group_of[j] == group_of[i]}
        if known is not None and not internal.issubset(known):
            parent, child = min(internal - known)
            start, first = ids[parent], ids[child]
        else:
            first = None
        parents = {start: None}
        queue = deque([start])
        while queue:
            current = queue.popleft()
            if current == first or (first is None and start in reverse[current]):
                path = [names[start]]
                while current is not None:
                    path.append(names[current])
                    current = parents[current]
                yield path, internal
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


def _scan(graph, rules, roots, applied, *, cyclic=None, previous=None, unused=None):
    rules = [rule for rule in rules if rule["type"] not in METRICS]
    if not rules:
        return []
    adjacency = graph.adjacency()
    findings = []

    def emit(rule, target, scope, path, **fields):
        parent, child = path[-2:]
        if rule["type"] == "redundant-dependency":
            parent = path[0]
        findings.append(
            {
                "id": rule["id"],
                "type": rule["type"],
                "severity": rule["severity"],
                "target": target,
                "scope": scope,
                "path": path,
                **graph.edge_evidence(parent, child),
                **fields,
            }
        )

    for root in roots:
        views = {}
        for rule in rules:
            if root not in applied[rule["id"]]:
                continue
            kind = rule["type"]
            scope = "run" if kind == "runtime-tool" else rule.get("scope", "all")
            if scope not in views:
                parents = walk(adjacency, [root], scope)
                views[scope] = parents, sorted({n for n, _ in parents})
            parents, names = views[scope]

            def selected(name, rule=rule):
                return matches(name, rule.get("match", ["*"])) and not matches(name, rule.get("exclude", ()))

            if kind == "cycle":
                key = (root, rule["id"])
                known = previous.get(key, set()) if previous is not None else None
                for path, edges in cycles(adjacency, names, known):
                    emit(rule, root, scope, path, access_path=path_to(parents, path[0], scope))
                    if cyclic is not None:
                        cyclic.setdefault(key, set()).update(edges)
                        findings[-1]["_edges"] = edges
            elif kind == lint_usage.RULE:
                for parent in names:
                    for child in unused.get(parent, ()):
                        if selected(child):
                            emit(
                                rule, root, "build", [parent, child], advisory=True,
                                access_path=path_to(parents, parent, "all"),
                            )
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

    return findings


def _changed_edge(old, new, item):
    """First newly traversable edge on the witness, including changes of role."""
    paths = []
    if item["type"] == "redundant-dependency":
        paths.append(([item["from"], item["to"]], item["scope"]))
    paths.append((item["path"], item["scope"]))
    if "access_path" in item:
        paths.append((item["access_path"], "all"))
    for path, role in paths:
        for parent, child in pairwise(path):
            previous = old.edges.get((parent, child), ())
            if not previous or (role != "all" and role not in previous):
                return {**new.edge_evidence(parent, child), "previous_types": sorted(previous)}
            if role == "build":
                role = "run"
    return None


def _identity(item):
    # A shorter witness or a moved YAML declaration does not introduce a violation.
    consumer = item["from"] if item["type"] in ("redundant-dependency", lint_usage.RULE) else None
    return item["target"], item["id"], item["scope"], consumer, item["to"]


def _partition(before, after, old_cycles, new_cycles):
    old = {_identity(f) for f in before if f["type"] != "cycle"}
    current = {_identity(f) for f in after if f["type"] != "cycle"}
    new, existing, resolved = [], [], []
    for item in after:
        if item["type"] == "cycle":
            key = item["target"], item["id"]
            known = item.pop("_edges").issubset(old_cycles.get(key, set()))
        else:
            known = _identity(item) in old
        (existing if known else new).append(item)
    for item in before:
        if item["type"] == "cycle":
            key = item["target"], item["id"]
            gone = item.pop("_edges").isdisjoint(new_cycles.get(key, set()))
        else:
            gone = _identity(item) not in current
        if gone:
            resolved.append(item)
    return new, existing, resolved


def _sort_key(item):
    return item["target"], item["id"], item.get("from", ""), item.get("to", ""), item["scope"]


def check(
    graph, rules, targets=None, fail_on="error", *, baseline=None, history=None, sizes=None,
    strict_context=False, traces=None, baseline_traces=None,
):
    if fail_on not in ("error", "warning", "never"):
        raise ValueError(f"Unknown lint failure threshold: {fail_on}")
    roots = sorted(set(graph.targets if targets is None else targets))
    missing = set(roots) - graph.nodes.keys()
    if missing or not roots:
        raise ValueError("Unknown or empty lint target selection: " + ", ".join(sorted(missing)))
    applied = {r["id"]: {t for t in roots if matches(t, r.get("targets", ["*"]))} for r in rules}
    budgets = [r for r in rules if r["type"] in METRICS]
    usage_rules = [r for r in rules if r["type"] == lint_usage.RULE]
    comparison = {}
    old_unused = unused = None
    if usage_rules:
        if traces is None or (baseline is not None) != (baseline_traces is not None):
            raise ValueError("Supply --trace and, with --baseline, a matching --baseline-trace")
        if any(rule.get("severity") != "warning" for rule in usage_rules):
            raise ValueError("Trace findings require severity warning")
        selected = set().union(*(applied[r["id"]] for r in usage_rules))
        old_unused, unused, evidence = lint_usage.evaluate(graph, baseline, selected, traces, baseline_traces)
        comparison["usage"] = evidence
    elif traces is not None or baseline_traces is not None:
        raise ValueError("Traces require an unused-build-dependency rule")
    if baseline is None:
        if strict_context:
            raise ValueError("--strict-context requires --baseline")
        if budgets or history is not None or sizes is not None:
            raise ValueError("Growth rules and measurements require --baseline")
        findings = _scan(graph, rules, roots, applied, unused=unused)
    else:
        if strict_context:
            require_context(baseline.metadata, graph.metadata)
        if history is not None:
            check_history(history, (baseline, graph), strict=strict_context)
        absent = set(roots) - baseline.nodes.keys()
        if absent:
            raise ValueError("Targets missing from baseline: " + ", ".join(sorted(absent)))
        old_cycles, new_cycles = {}, {}
        before = _scan(baseline, rules, roots, applied, cyclic=old_cycles, unused=old_unused)
        after = _scan(graph, rules, roots, applied, cyclic=new_cycles, previous=old_cycles, unused=unused)
        findings, existing, resolved = _partition(before, after, old_cycles, new_cycles)
        for item in findings:
            item["changed_edge"] = _changed_edge(baseline, graph, item)
        metrics = compare_metrics(
            baseline, graph, budgets, applied, history, sizes, strict_context=strict_context
        )
        findings.extend(row for row in metrics if row["exceeded"])
        comparison = {
            **comparison,
            "baseline": {
                "context": compare_context(baseline.metadata, graph.metadata),
                "new": len(findings),
                "existing": sorted(existing, key=_sort_key),
                "resolved": sorted(resolved, key=_sort_key),
            },
            "metrics": metrics,
        }
    findings.sort(key=_sort_key)
    summary = {level: sum(f["severity"] == level for f in findings) for level in ("error", "warning")}
    failed = fail_on != "never" and any(
        not f.get("advisory") and (f["severity"] == "error" or fail_on == "warning") for f in findings
    )
    return {
        "format_version": 1,
        "query": "lint",
        "targets": roots,
        "applied": {name: sorted(targets) for name, targets in applied.items()},
        "fail_on": fail_on,
        "failed": failed,
        "summary": summary,
        "findings": findings,
        **comparison,
    }


def render(report, limit=None):
    lines = []
    counts = Counter()

    def visible(item):
        key = item["target"], item["id"]
        counts[key] += 1
        return limit is None or counts[key] <= limit

    if "baseline" in report:
        limit = limit or 20
        delta = report["baseline"]
        conflicts = [k for k, v in delta["context"].items() if v == "conflicting"]
        if conflicts:
            lines.append("Warning: baseline context differs in " + ", ".join(conflicts))
        lines.append(
            f"Baseline: {delta['new']} new, {len(delta['existing'])} existing, {len(delta['resolved'])} resolved"
        )
    if "usage" in report:
        lines.append("Trace review is advisory. Missing observations cannot prove a build dependency unused.")
        for row in report["usage"]:
            if row["skipped"]:
                lines.append(f"  Skipped {row['consumer']}   " + ", ".join(row["skipped"]))
            elif row["unknown_providers"]:
                lines.append(f"  Unknown for {row['consumer']}   " + ", ".join(row["unknown_providers"]))
    for item in sorted(report.get("metrics", []), key=lambda m: not m["exceeded"]):
        if not visible(item):
            continue
        status = item["severity"] if item["exceeded"] else "ok"
        subject = f" / {item['to']}" if "to" in item else ""
        budget = f"{item['limit']}%" if item["relative"] else f"{item['limit']} {item['unit']}"
        lines.append(
            f"{status} [{item['id']}] {item['target']}{subject} ({item['type']}) "
            f"{item['before']} -> {item['after']} {item['unit']} ({item['delta']:+}, allowed +{budget})"
        )
        if item.get("added"):
            added = item["added"]
            more = f" (+{len(added) - limit} more)" if len(added) > limit else ""
            lines.append("  Added: " + ", ".join(added[:limit]) + more)
    for item in report["findings"]:
        if item["type"] in METRICS or not visible(item):
            continue
        source = " at " + location(item["origin"]) if item["origin"] else ""
        path = " -> ".join(item["path"])
        if item["type"] == lint_usage.RULE:
            path = f"Unobserved build input   {path}"
            if "run" in item["types"]:
                path += "   retain runtime role"
        elif item["type"] == "redundant-dependency":
            path = (
                f"Review {item['from']} -> {item['to']}. Alternative: {path}. "
                "Check dependency configuration before removing the edge."
            )
        lines.append(f"{item['severity']} [{item['id']}] {item['target']} ({item['scope']}) {path}{source}")
        edge = item.get("changed_edge")
        if edge:
            origin = " at " + location(edge["origin"]) if edge["origin"] else ""
            lines.append(f"  Changed edge: {edge['from']} -> {edge['to']} [{'/'.join(edge['types'])}]{origin}")
    if limit is not None:
        for (root, rule), count in sorted(counts.items()):
            if count > limit:
                lines.append(f"[{rule}] {root}: {count - limit} more rows (use --format json for all)")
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
    parser.add_argument(
        "--baseline", metavar="FILE", help="Only fail on new findings vs this graph snapshot (- for stdin)"
    )
    parser.add_argument(
        "--strict-context", action="store_true", help="Require comparable baseline, snapshot and timing contexts"
    )
    parser.add_argument("--trace", action="append", metavar="JSONL", help="Current bst-trace journal (repeatable)")
    parser.add_argument("--baseline-trace", action="append", metavar="JSONL", help="Baseline bst-trace journal (repeatable)")
    parser.add_argument("--baseline-size", metavar="FILE", help="Baseline bst-du JSON report for size-growth")
    parser.add_argument("--size", metavar="FILE", help="Current bst-du JSON report for size-growth")
    parser.add_argument("--build-history", metavar="FILE", help="Common job timings for critical-path-growth")
    parser.add_argument(
        "--limit",
        type=positive_int,
        metavar="N",
        help="Text rows per rule and target (default: 20 with --baseline, unlimited otherwise)",
    )
    parser.add_argument("--config", metavar="FILE", help="Versioned YAML or JSON policy replacing the default checks")
    parser.add_argument(
        "--fail-on", choices=("error", "warning", "never"), default="error", help="Exit 1 threshold (default: error)"
    )
    project_arguments(parser)


def run(args):
    rules = policy(args.config)
    roots = args.targets + args.target
    if [args.snapshot, args.baseline, *(args.trace or ()), *(args.baseline_trace or ())].count("-") > 1:
        raise ValueError("Only one input may be read from stdin")
    if args.trace and not args.config:
        rules.append({"id": "unused-build", "type": lint_usage.RULE, "severity": "warning"})
    if (args.trace or args.baseline_trace or any(r["type"] == lint_usage.RULE for r in rules)) and not args.snapshot:
        raise ValueError("Trace review requires --snapshot")
    if not args.baseline and (
        args.build_history or args.baseline_size or args.size or any(r["type"] in METRICS for r in rules)
    ):
        raise ValueError("Growth rules and measurements require --baseline")
    if bool(args.baseline_size) != bool(args.size):
        raise ValueError("Supply both --baseline-size and --size")

    baseline = read_snapshot(args.baseline) if args.baseline else None
    history = read_history(args.build_history) if args.build_history else None
    sizes = (read_sizes(args.baseline_size), read_sizes(args.size)) if args.size else None
    if args.snapshot:
        if args.directory or args.option:
            raise ValueError("Offline snapshots cannot use -C or project options")
        graph = read_snapshot(args.snapshot)
        selected = roots or None
    else:
        if not roots:
            raise ValueError("Supply at least one live target or --snapshot")
        selected = None  # Use resolved BuildStream target names.
        graph = capture(
            list(dict.fromkeys(roots)),
            args.directory,
            args.option,
            timeout=args.timeout,
            output_limit=args.output_limit,
        )
    result = check(
        graph,
        rules,
        selected,
        args.fail_on,
        baseline=baseline,
        history=history,
        sizes=sizes,
        strict_context=args.strict_context,
        traces=streams(args.trace) if args.trace else None,
        baseline_traces=streams(args.baseline_trace) if args.baseline_trace else None,
    )
    print(
        json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True)
        if args.format == "json"
        else render(result, args.limit)
    )
    return int(result["failed"])


def main(argv=None):
    return command("bst-lint", configure, run, argv, intermixed=True)

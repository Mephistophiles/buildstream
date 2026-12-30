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
"""Read-only consumer analysis and counterfactual dependency graphs."""

from collections import deque
from dataclasses import replace

from bst_tools.core.scope import (
    ROLES,
    SCOPES,
    destination_state,
    next_phase,
    path_to,
    walk,
)


def _scopes(scope):
    if scope not in SCOPES:
        raise ValueError(f"Unknown scope: {scope}")
    return SCOPES if scope == "all" else (scope,)


def _targets(graph, targets):
    roots = sorted(set(graph.targets if targets is None else targets))
    missing = set(roots) - graph.nodes.keys()
    if missing:
        raise ValueError("Unknown targets: " + ", ".join(sorted(missing)))
    if not roots:
        raise ValueError("At least one target is required")
    return roots


def _names(states):
    return {name for name, _ in states}


def _consumer_edges(incoming, roots, element, scope):
    """Invert only transitions that can lead to this destination, once per scope."""
    end = destination_state(element, scope)
    follow = end[1]
    forward = {end: []}
    pending = [end]
    if scope == "build" and element in roots:
        forward[element, scope] = []  # Zero hops, even without a runtime route back.
    while pending:
        child = pending.pop()
        for name, kinds in incoming[child[0]]:
            # Only the initial hop can be in build phase. A root reached
            # again at runtime has a separate set of outgoing transitions.
            if scope == "build" and name in roots and next_phase(scope, kinds):
                forward.setdefault((name, scope), []).append(child)
            if next_phase(follow, kinds):
                parent = name, follow
                if parent not in forward:
                    forward[parent] = []
                    pending.append(parent)
                forward[parent].append(child)
    # Reverse discovery order need not match forward BFS tie breaking.
    for children in forward.values():
        children.sort()
    return forward


def _consumer_view(forward, target, element, scope):
    start = target, scope
    if start not in forward:
        return {"path": None, "direct": [], "transitive": []}

    # Every visited state lies on a walk from this target to the query.
    # Continue through the destination to include consumers in its cycles.
    parents = {start: None}
    pending = deque(parents)
    direct = set()
    while pending:
        state = pending.popleft()
        for child in forward[state]:
            if child[0] == element and state[0] != element:
                direct.add(state[0])
            if child not in parents:
                parents[child] = state
                pending.append(child)
    return {
        "path": path_to(parents, element, scope),
        "direct": sorted(direct),
        "transitive": sorted(_names(parents) - direct - {element}),
    }


def consumers(graph, element, *, targets=None, scope="all"):
    """Partition consumers by minimum distance within each target's scope."""
    if element not in graph.nodes:
        raise ValueError(f"Element is absent from the loaded graph: {element}")
    roots = _targets(graph, targets)
    scopes = _scopes(scope)
    incoming = graph.adjacency(reverse=True)
    rows = [{"target": target, "scopes": {}} for target in roots]
    selected = set(roots)
    for role in scopes:
        forward = _consumer_edges(incoming, selected, element, role)
        for row in rows:
            row["scopes"][role] = _consumer_view(forward, row["target"], element, role)
        del forward
    affected = [row["target"] for row in rows if row["scopes"][scope]["path"]]
    return {
        "format_version": 1,
        "query": "impact",
        "mode": "consumers",
        "scope": scope,
        "element": element,
        "targets": rows,
        "affected_targets": affected,
        "observed_keys": None,
        "cache_checked": False,
    }


def simulate(graph, *, targets=None, remove=(), remove_edges=(), remove_roles=()):
    """Apply a batch against the original declarations without mutating the snapshot."""
    roots = _targets(graph, targets)
    deleted = set(remove)
    missing = deleted - graph.nodes.keys()
    if missing:
        raise ValueError("Unknown elements: " + ", ".join(sorted(missing)))
    if deleted.intersection(roots):
        raise ValueError("Cannot remove a selected target. Select surviving roots with --target.")
    cuts = {}
    for parent, child in remove_edges:
        edge = parent, child
        if edge not in graph.edges:
            raise ValueError(f"Unknown dependency: {parent} -> {child}")
        cuts[edge] = set(graph.edges[edge])
    for parent, child, role in remove_roles:
        edge = parent, child
        if role not in ROLES or role not in graph.edges.get(edge, ()):
            raise ValueError(f"Unknown dependency role: {parent} -> {child} [{role}]")
        cuts.setdefault(edge, set()).add(role)
    if not deleted and not cuts:
        raise ValueError("Specify at least one removal")

    edges = {}
    for edge, kinds in graph.edges.items():
        parent, child = edge
        if parent in deleted or child in deleted:
            continue
        remaining = kinds - cuts[edge] if edge in cuts else kinds
        if remaining:
            edges[edge] = remaining

    def keep(mapping):
        return {n: v for n, v in mapping.items() if n not in deleted} if mapping is not None else None

    # Disconnected elements may still serve other roots. Only reachability
    # determines which ones disappear from each selected target.
    return replace(
        graph,
        targets=roots,
        nodes=keep(graph.nodes),
        edges=edges,
        details=keep(graph.details),
        provenance=keep(graph.provenance),
        # Simulated edge changes can invalidate observed cache hits even for surviving nodes.
        cache_state=None,
    )


def _delta(old_adj, new_adj, target, scope, changed_edges):
    before = walk(old_adj, [target], scope)
    after = walk(new_adj, [target], scope)
    old_names, new_names = _names(before) - {target}, _names(after) - {target}

    # An unmodified shortest path can hide a lost longer route. Seed the
    # descendants of every cut that was actually traversable in this phase.
    seeds = set()
    follow = "all" if scope == "all" else "run"
    for (parent, child), old, new in changed_edges:
        for phase in {scope, follow}:
            if (parent, phase) not in before:
                continue
            if old and next_phase(phase, old) and not (new and next_phase(phase, new)):
                seeds.add(child)
    touched = _names(walk(old_adj, seeds, follow))
    retained = sorted(touched & new_names & old_names)
    return {
        "before": len(old_names),
        "after": len(new_names),
        "removed": sorted(old_names - new_names),
        "added": sorted(new_names - old_names),
        "retained": [{"name": n, "path": path_to(after, n, scope)} for n in retained],
    }, old_names & new_names


def build_input_changes(graph, edited, consumer):
    """Report the local staging delta even if the consumer is nested below a target."""
    changes = [
        (edge, kinds, edited.edges.get(edge))
        for edge, kinds in graph.edges.items()
        if edge[0] == consumer and kinds != edited.edges.get(edge)
    ]
    view, _ = _delta(graph.adjacency(), edited.adjacency(), consumer, "build", changes)
    return view


def _observed_keys(old, new, names):
    changed, unknown = [], []
    for name in sorted(names):
        before, after = old.nodes[name]["key"], new.nodes[name]["key"]
        if before is None or after is None:
            unknown.append(name)
        elif before != after:
            changed.append({"name": name, "old": before, "new": after})
    return {"changed": changed, "unknown": unknown}


def compare_impact(old, new, *, targets=None, scope="all", simulated=False):
    """Compare selected roots. Never interpret keys copied during simulation."""
    scopes = _scopes(scope)
    if targets is None:
        roots = sorted(set(old.targets) & set(new.targets))
        added, removed = sorted(set(new.targets) - set(old.targets)), sorted(set(old.targets) - set(new.targets))
    else:
        roots = _targets(old, targets)
        _targets(new, roots)
        added, removed = [], []
    old_adj, new_adj = old.adjacency(), new.adjacency()
    changes = [
        (edge, old.edges.get(edge), new.edges.get(edge))
        for edge in sorted(old.edges.keys() | new.edges.keys())
        if old.edges.get(edge) != new.edges.get(edge)
    ]
    rows = []
    for target in roots:
        views = {}
        keys = None
        for role in scopes:
            views[role], common = _delta(old_adj, new_adj, target, role, changes)
            if role == scope and not simulated:
                keys = _observed_keys(old, new, common | {target})
        rows.append({"target": target, "scopes": views, "observed_keys": keys})
    return {
        "format_version": 1,
        "query": "impact",
        "mode": "simulate" if simulated else "compare",
        "scope": scope,
        "targets": rows,
        "targets_added": added,
        "targets_removed": removed,
        "cache_checked": False,
    }


def removal_impact(graph, *, targets=None, scope="all", remove=(), remove_edges=(), remove_roles=()):
    new = simulate(graph, targets=targets, remove=remove, remove_edges=remove_edges, remove_roles=remove_roles)
    return simulation_report(graph, new, scope=scope)


def simulation_report(graph, new, *, scope="all"):
    """Report a previously simulated graph, including an empty review batch."""
    result = compare_impact(graph, new, targets=new.targets, scope=scope, simulated=True)
    result["removals"] = {
        "elements": sorted(graph.nodes.keys() - new.nodes.keys()),
        "edges": [
            {"from": a, "to": b, "roles": sorted(kinds - new.edges.get((a, b), frozenset()))}
            for (a, b), kinds in sorted(graph.edges.items())
            if new.edges.get((a, b)) != kinds
        ],
    }
    return result


def has_impact(report):
    if report["mode"] == "consumers":
        return bool(report["affected_targets"])
    if report["targets_added"] or report["targets_removed"]:
        return True
    for row in report["targets"]:
        if any(v["removed"] or v["added"] for v in row["scopes"].values()):
            return True
        if row["observed_keys"] and row["observed_keys"]["changed"]:
            return True
    return False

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
"""Select declaration edits and verify their witnesses on the combined graph."""

from itertools import groupby

from .costs import Work, rank
from .traversal import path_to, reachable, walk


def select(graph, roots, adjacency, redundant, exclusive, consumer, limit, *, eligible=None):
    """Select whole declarations before applying the output limit."""
    candidates = []
    if consumer is None:
        # Removing both roles is a single edit, even if they use different paths.
        for (parent, child), roles in sorted(redundant.items()):
            candidates.append((parent, child, sorted(roles)))
        candidates.sort(key=lambda e: len(graph.edges[e[:2]]) != len(e[2]))
    else:
        # Dropping the build side of a dual declaration retains its runtime
        # edge, so none of the child's exclusive cold jobs disappear.
        rows = []
        for child, types in adjacency[consumer]:
            if "build" in types and (eligible is None or child in eligible):
                work = exclusive.get(child, Work()) if "run" not in types else Work()
                rows.append({"from": consumer, "to": child, **work.fields()})
        candidates = [(consumer, row["to"], ["build"]) for row in rank(rows, None)]

    paths = walk(adjacency, roots) if candidates else {}
    edits = []
    for parent, child, roles in candidates[:limit]:
        remaining = sorted(graph.edges[parent, child].difference(roles))
        edits.append(
            {
                **graph.edge_evidence(parent, child),
                "action": "remove-role" if remaining else "remove-edge",
                "removed_roles": roles,
                "remaining": remaining,
                "path": [*path_to(paths, parent, "all"), child],
            }
        )
    return {
        "mode": "preserve-roles" if consumer is None else "review-build",
        "consumer": consumer,
        "total": len(candidates),
        "edits": edits,
        "lost_build_inputs": [],
    }


def validate(proposal, adjacency, edited):
    """Require a surviving replacement for each role in a structural simplification.

    In a DAG a build route starts with a build edge and continues via runtime
    edges. Replacing each removed hop this way preserves every consumer's
    scopes, including those of intermediate elements that are not roots.
    """
    after = edited.adjacency()
    consumer = proposal["consumer"]
    if consumer is not None:
        before_inputs = reachable(adjacency, consumer, "build")
        proposal["lost_build_inputs"] = sorted(before_inputs - reachable(after, consumer, "build"))

    # Group by consumer so several edits share one traversal per role.
    by_parent = sorted(proposal["edits"], key=lambda edit: edit["from"])
    for parent, group in groupby(by_parent, key=lambda edit: edit["from"]):
        edits = list(group)
        destination = edits[0]["to"] if len(edits) == 1 else None
        paths = {}
        for edit in edits:
            edit["alternatives"] = {}
            for role in edit["removed_roles"]:
                if role not in paths:
                    paths[role] = walk(after, [parent], role, destination=destination)
                path = path_to(paths[role], edit["to"], role)
                if not path and consumer is None:
                    raise ValueError(f"Combined edits lose {role} dependency: {parent} -> {edit['to']}")
                edit["alternatives"][role] = path


def evaluate(proposal, adjacency, compare):
    """Compare every hypothesis to the original graph and replay the selected batch once."""
    edits = proposal["edits"]
    consumer = proposal["consumer"]
    roles = [(edit["from"], edit["to"], role) for edit in edits for role in edit["removed_roles"]]
    edited, combined = compare(roles)
    validate(proposal, adjacency, edited)
    if consumer is not None:
        inputs = reachable(adjacency, consumer, "build")
    for edit in edits:
        # Preserved roles imply the same staged inputs and cold work for any
        # subset. Build input hypotheses need independent simulations.
        individual = combined
        if consumer is not None:
            if len(edits) == 1:
                edit["lost_build_inputs"] = proposal["lost_build_inputs"]
            else:
                single, individual = compare([(consumer, edit["to"], "build")])
                edit["lost_build_inputs"] = sorted(inputs - reachable(single.adjacency(), consumer, "build"))
        edit["savings"] = {
            key: individual[key]
            for key in ("avoided", "critical_path_saved_seconds", "scheduled_saved_seconds", "rebuild_avoided")
            if key in individual
        }
    return edited, combined

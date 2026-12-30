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
"""Review staged providers against one build journal, keeping attempts isolated."""

from collections import defaultdict, deque

from . import syscall_coverage
from .keygraph import members
from .trace import DEFAULT_LIMIT, replay, sandbox_path
from .trace_context import compatibility
from .traversal import components


class _Evidence:
    """Accumulate whole-attempt evidence before filtering individual witnesses."""

    def __init__(self, filename, provider, only_unobserved):
        self.filename = filename
        self.provider = provider
        self.only_unobserved = only_unobserved
        self.observed = defaultdict(set)
        self.matches = defaultdict(set)
        self.history = defaultdict(list)
        self.uncertain = defaultdict(lambda: defaultdict(set))

    def stage(self, item, path, candidate, first):
        index = item["attempt"]
        provider = candidate.element
        if path == self.filename:
            self.matches[index].add(provider)
            self.history[index].append(
                {
                    "provider": provider,
                    "artifact": candidate.artifact,
                    "after_action": item["action_count"],
                }
            )
        if item["action_count"]:
            self.uncertain[index][provider].add("late-stage")
        if candidate != first:
            self.uncertain[index][provider].add("overlapping-path")
            self.uncertain[index][first.element].add("overlapping-path")

    def keep_input(self, item, event):
        index = item["attempt"]
        provider = event["provider"]
        if provider is not None:
            if event["operation"] in ("execve", "openat", "read", "pread64"):
                self.observed[index].add(provider)
            else:
                self.uncertain[index][provider].add("metadata-probe")
        if self.filename is not None and event["path"] != self.filename:
            return False
        # Ambiguities belong to the attempt. An attributed input implies
        # observed or uncertain status, so it cannot appear in an unobserved row.
        return provider is None or (not self.only_unobserved and (self.provider is None or self.provider == provider))


def _runtime_graph(adjacency, roots):
    """Index the reachable runtime graph and keep a BFS forest for witnesses."""
    index = {}
    parents, forward, reverse = [], [], []

    def discover(name, parent):
        index[name] = len(index)
        parents.append(parent)
        forward.append([])
        reverse.append([])
        pending.append(name)

    # Finish each root in declaration order. An earlier root already covers
    # every descendant of a visited node, even when a later route is shorter.
    pending = deque()
    for root in roots:
        if root in index:
            continue
        discover(root, None)
        while pending:
            name = pending.popleft()
            parent = index[name]
            for child, kinds in adjacency[name]:
                if "run" not in kinds:
                    continue
                if child not in index:
                    discover(child, parent)
                forward[parent].append(index[child])
                reverse[index[child]].append(parent)
    return list(index), parents, forward, reverse


def _routes(adjacency, consumer, staged, *, witnesses=True):
    """One example path and every direct build root for each staged provider."""
    roles = {}
    if adjacency is not None:
        roles = {root: sorted(kinds) for root, kinds in adjacency[consumer] if "build" in kinds}
    paths = {root: [consumer, root] for root in roles} if witnesses else {}
    roots = defaultdict(list)
    if not staged or not roles:
        return roles, paths, roots

    ordered = list(roles)
    positions = {root: i for i, root in enumerate(ordered)}
    names, parents, forward, reverse = _runtime_graph(adjacency, ordered)
    component, groups = components(forward, reverse)
    masks = [0] * len(groups)
    # Components are in topological order. All members of a cycle inherit
    # the same roots, including direct build inputs inside the cycle.
    for number, group in enumerate(groups):
        mask = masks[number]
        masks[number] = 0
        for node in group:
            name = names[node]
            if name in positions:
                mask |= 1 << positions[name]
        for node in group:
            for child in forward[node]:
                target = component[child]
                if target != number:
                    masks[target] |= mask
            name = names[node]
            if name not in staged:
                continue
            roots[name] = members(mask, ordered)
            if witnesses and name not in paths:
                path = []
                current = node
                while current is not None:
                    path.append(names[current])
                    current = parents[current]
                paths[name] = [consumer, *reversed(path)]
    return roles, paths, roots


def _dependencies(item, adjacency, evidence, exit_code, context_gaps, *, summary):
    uncertain = evidence.uncertain[item["attempt"]]
    observed = evidence.observed[item["attempt"]]
    staged = item["staged"]
    providers = set(staged) | set(item.get("integrations", ()))
    for name in item.get("integrations", ()):
        uncertain[name].add("integration-command")
    roles, paths, roots = _routes(adjacency, item["element"], providers, witnesses=not summary)
    inputs = defaultdict(list)
    files = defaultdict(list)
    for event in item.get("file_events", ()):
        if event["provider"] is not None:
            files[event["provider"]].append(event)
    supplies = defaultdict(list)
    for event in item.get("inputs", ()):
        if event["provider"] is not None:
            inputs[event["provider"]].append(event)

    # Work with the entire attempt before applying any display filters.
    for name in sorted(providers):
        if adjacency is not None and name not in roots:
            uncertain[name].add("outside-build-scope")
        for root in roots[name]:
            if root == name:
                continue
            if name in observed:
                supplies[root].append(name)
            if name in uncertain:
                uncertain[root].add("uncertain-runtime-input")

    blockers = set(item["gaps"])
    blockers.update(context_gaps)
    if exit_code:
        blockers.add("unsuccessful-run")
    if not observed:
        blockers.add("no-attributed-inputs")
    if adjacency is not None and any(not roots[name] for name in staged):
        blockers.add("inconsistent-build-scope")
    if not item["key"]:
        blockers.add("missing-key")

    for name in sorted(roles if summary else providers | roles.keys()):
        reasons = set(uncertain[name])
        if not staged.get(name):
            reasons.add("no-staged-files")
        if name in observed:
            status = "observed"
        elif supplies[name]:
            status = "via-runtime"
        else:
            reasons.update(blockers)
            status = "unknown" if reasons else "unobserved"
        if summary:
            yield {"provider": name, "status": status}
            continue
        yield {
            "provider": name,
            "roles": roles.get(name, []),
            "path": paths.get(name),
            "build_roots": roots[name],
            "supplies": supplies[name],
            "staged_paths": staged.get(name, 0),
            "status": status,
            "reasons": sorted(reasons),
            "inputs": inputs[name],
            "file_events": files[name],
        }


def analyze(
    stream,
    *,
    graph=None,
    consumer=None,
    provider=None,
    filename=None,
    only_unobserved=False,
    limit=DEFAULT_LIMIT,
    batch=None,
    consumers=None,
):
    """Return evidence about staged files. No trace v1 absence proves dispensability."""
    if filename is not None:
        filename = sandbox_path(filename)
    evidence = _Evidence(filename, provider, only_unobserved)
    return _analyze(stream, graph, consumer, consumers, limit, batch, evidence, summary=False)


def summarize(stream, *, graph, consumer=None, consumers=None, limit=DEFAULT_LIMIT, batch=None):
    """Internal review projection. Keep direct build statuses and attempt coverage only."""
    evidence = _Evidence(None, None, False)
    return _analyze(stream, graph, consumer, consumers, limit, batch, evidence, summary=True)


def _analyze(stream, graph, consumer, consumers, limit, batch, evidence, *, summary):
    report = replay(
        stream,
        graph=graph,
        element=consumer,
        elements=consumers,
        limit=limit,
        batch=batch,
        on_stage=evidence.stage,
        keep_input=evidence.keep_input,
        summary=summary,
    )
    if graph is not None and graph.metadata.get("strict") is not True:
        raise ValueError("Use a strict snapshot for usage analysis")
    adjacency = graph.adjacency() if graph is not None else None
    report["compatibility"] = compatibility(report, graph)
    # Without a snapshot these are staged-file observations only. No declared
    # role can be selected for an edit. With a graph, gate before filtering.
    context_gaps = report["compatibility"]["reasons"] if graph is not None else ()
    if summary:
        for item in report["attempts"]:
            rows = _dependencies(item, adjacency, evidence, report["exit_code"], context_gaps, summary=True)
            item["providers"] = {row["provider"]: row["status"] for row in rows}
            del item["staged"]
            item.pop("integrations", None)
        return report

    provider, filename, only_unobserved = evidence.provider, evidence.filename, evidence.only_unobserved
    report["query"] = "usage"
    report["snapshot"] = graph is not None
    report["filters"] = {
        "consumer": consumer,
        "provider": provider,
        "file": filename,
        "only_unobserved": only_unobserved,
    }
    for item in report["attempts"]:
        index = item["attempt"]
        rows = []
        for row in _dependencies(item, adjacency, evidence, report["exit_code"], context_gaps, summary=False):
            if provider is not None and row["provider"] != provider:
                continue
            if only_unobserved and row["status"] != "unobserved":
                continue
            if filename is not None and row["provider"] not in evidence.matches[index]:
                continue
            rows.append(row)
        if filename is not None:
            item["staged_owners"] = evidence.history[index]
        item["action_count"] = len(item["actions"])
        item["dependencies"] = rows
        item["ambiguous"] = [event for event in item.pop("inputs") if event["provider"] is None]
        item["ambiguous_files"] = [event for event in item.pop("file_events", []) if event["provider"] is None]
        for field in ("staged", "actions", "requests"):
            del item[field]
    return report


_OPERATIONS = {
    "execve": "executed",
    "openat": "opened",
    "read": "read data from",
    "pread64": "read data at an offset from",
    "access": "checked access to",
    "faccessat": "checked access to",
    "newfstatat": "queried metadata for",
    "statx": "queried metadata for",
}


def _ambiguities(events, file_query):
    yield "  Ambiguous inputs for the whole attempt (independent of provider filters)"
    yield "    Sandbox actions are numbered from 1 in each attempt. Each line shows a syscall."
    for event in sorted(events, key=lambda event: (event["action"], event["candidate_count"])):
        operation = event["operation"]
        count = event["candidate_count"]
        owners = f"owners 1 through {count}" if file_query else f"{count} possible owners"
        yield (
            f"    action {event['action']}   {operation} ({_OPERATIONS[operation]}) {event['path']!r}"
            f"   {owners} at observation time"
        )


def render(report):
    lines = [
        f"Run {report['run_id']}   exit {report['exit_code']}",
        "Unobserved means review only. Trace v1 cannot prove a dependency unused.",
    ]
    if not report["snapshot"]:
        lines.append("Staged providers only. Supply --snapshot to check dependency paths.")
    elif report["compatibility"]["reasons"]:
        lines.append("Build suggestions withheld   " + ", ".join(report["compatibility"]["reasons"]))
    if report["filters"]["file"]:
        lines.append(f"Staged file {report['filters']['file']!r}   status covers the whole provider")
    skipped = 0
    for item in report["attempts"]:
        ambiguous = item["ambiguous"] + item["ambiguous_files"]
        has_evidence = item["dependencies"] or ambiguous or item.get("staged_owners")
        if not has_evidence and not syscall_coverage.blocker(item) and len(report["attempts"]) > 1:
            skipped += 1
            continue
        gaps = ", ".join(item["gaps"]) or "selected syscalls only"
        lines.append(f"#{item['attempt']} {item['element']}   {item['status']}   coverage {item['coverage']} ({gaps})")
        lines.extend("  " + line for line in syscall_coverage.details(item))
        numbers = {}
        for stage in item.get("staged_owners", ()):
            owner = (stage["provider"], stage["artifact"])
            number = numbers.setdefault(owner, len(numbers) + 1)
            action = stage["after_action"]
            when = f"after action {action}" if action else "before first action"
            lines.append(f"  owner {number}   staged {when}   {stage['provider']}   {stage['artifact']!r}")
        for row in item["dependencies"]:
            role = "+".join(row["roles"]) or ("transitive" if row["path"] else "staged")
            reasons = ", ".join(row["reasons"])
            lines.append(
                f"  {row['status']:<12} {row['provider']}   {role}   {row['staged_paths']} staged"
                + (f"   ({reasons})" if reasons else "")
            )
            if row["path"] and len(row["path"]) > 2:
                lines.append("    path   " + " -> ".join(row["path"]))
            if len(row["build_roots"]) > 1:
                lines.append("    build roots   " + ", ".join(row["build_roots"]))
            if row["supplies"]:
                lines.append("    supplies   " + ", ".join(row["supplies"]))
            for event in row["inputs"] + row["file_events"]:
                lines.append(f"    action {event['action']}   {event['operation']}   {event['path']!r}")
        if not item["dependencies"]:
            lines.append("  No matching dependencies.")
        if ambiguous:
            lines.extend(_ambiguities(ambiguous, report["filters"]["file"]))
    if skipped:
        lines.append(f"Attempts with no matching dependencies   {skipped}")
    if not report["attempts"]:
        lines.append("No attempts observed. Input usage is unknown.")
    return "\n".join(lines)

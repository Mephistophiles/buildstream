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

from collections import defaultdict

from .trace import DEFAULT_LIMIT, replay, sandbox_path
from .traversal import path_to, walk


class _Staging:
    """Record conflicts and the ordered staging history of the requested path."""

    def __init__(self, filename):
        self.filename = filename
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
                    "after_action": len(item["actions"]),
                }
            )
        if item["actions"]:
            self.uncertain[index][provider].add("late-stage")
        if candidate != first:
            self.uncertain[index][provider].add("overlapping-path")
            self.uncertain[index][first.element].add("overlapping-path")


def _routes(adjacency, consumer, staged):
    """One example path and every direct build root for each staged provider."""
    roles = {}
    paths = {}
    roots = defaultdict(list)
    if adjacency is not None:
        for root, kinds in adjacency[consumer]:
            if "build" not in kinds:
                continue
            roles[root] = sorted(kinds)
            paths[root] = [consumer, root]
            if not staged:
                continue
            parents = walk(adjacency, [root], "run")
            for name, _ in parents:
                if name in staged:
                    roots[name].append(root)
                    if name not in paths:
                        paths[name] = [consumer, *path_to(parents, name, "run")]
    return roles, paths, roots


def _dependencies(item, adjacency, uncertain, exit_code):
    staged = item["staged"]
    providers = set(staged) | set(item.get("integrations", ()))
    for name in item.get("integrations", ()):
        uncertain[name].add("integration-command")
    roles, paths, roots = _routes(adjacency, item["element"], providers)
    inputs = defaultdict(list)
    observed = set()
    files = defaultdict(list)
    for event in item.get("file_events", ()):
        if event["provider"] is not None:
            files[event["provider"]].append(event)
            if event["operation"] in ("read", "pread64"):
                observed.add(event["provider"])
            else:
                uncertain[event["provider"]].add("metadata-probe")
    supplies = defaultdict(list)
    for event in item["inputs"]:
        if event["provider"] is not None:
            inputs[event["provider"]].append(event)
            observed.add(event["provider"])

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

    blockers = set(item["gaps"]) - {"unresolved-syscalls"}
    if exit_code:
        blockers.add("unsuccessful-run")
    if not observed:
        blockers.add("no-attributed-inputs")
    if adjacency is not None and any(not roots[name] for name in staged):
        blockers.add("inconsistent-build-scope")
    if not item["key"]:
        blockers.add("missing-key")

    for name in sorted(providers | roles.keys()):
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
    consumers=None,
):
    """Return evidence about staged files. No trace v1 absence proves dispensability."""
    if filename is not None:
        filename = sandbox_path(filename)
    staging = _Staging(filename)
    report = replay(stream, graph=graph, element=consumer, elements=consumers, limit=limit, on_stage=staging.stage)
    if graph is not None and graph.metadata.get("strict") is not True:
        raise ValueError("Use a strict snapshot for usage analysis")
    adjacency = graph.adjacency() if graph is not None else None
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
        for row in _dependencies(item, adjacency, staging.uncertain[index], report["exit_code"]):
            if provider is not None and row["provider"] != provider:
                continue
            if only_unobserved and row["status"] != "unobserved":
                continue
            if filename is not None:
                if row["provider"] not in staging.matches[index]:
                    continue
                for field in ("inputs", "file_events"):
                    row[field] = [event for event in row[field] if event["path"] == filename]
            rows.append(row)
        if filename is not None:
            item["staged_owners"] = staging.history[index]
        item["action_count"] = len(item["actions"])
        item["dependencies"] = rows
        item["ambiguous"] = [
            event
            for event in item.pop("inputs")
            if event["provider"] is None and (filename is None or filename == event["path"])
        ]
        item["ambiguous_files"] = [
            event
            for event in item.pop("file_events", [])
            if event["provider"] is None and (filename is None or filename == event["path"])
        ]
        for field in ("staged", "actions", "requests"):
            del item[field]
    return report


def render(report):
    lines = [
        f"Run {report['run_id']}   exit {report['exit_code']}",
        "Unobserved means review only. Trace v1 cannot prove a dependency unused.",
    ]
    if not report["snapshot"]:
        lines.append("Staged providers only. Supply --snapshot to check dependency paths.")
    if report["filters"]["file"]:
        lines.append(f"Staged file {report['filters']['file']!r}   status covers the whole provider")
    skipped = 0
    for item in report["attempts"]:
        ambiguous = item["ambiguous"] + item["ambiguous_files"]
        if not item["dependencies"] and not ambiguous and len(report["attempts"]) > 1:
            skipped += 1
            continue
        gaps = ", ".join(item["gaps"]) or "selected syscalls only"
        lines.append(f"#{item['attempt']} {item['element']}   {item['status']}   coverage {item['coverage']} ({gaps})")
        for stage in item.get("staged_owners", ()):
            lines.append(f"  staged after action {stage['after_action']}   {stage['provider']}   {stage['artifact']!r}")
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
        for event in ambiguous:
            lines.append(f"  ambiguous owner   action {event['action']}   {event['operation']}   {event['path']!r}")
        if not item["dependencies"]:
            lines.append("  No matching dependencies.")
    if skipped:
        lines.append(f"Attempts with no matching dependencies   {skipped}")
    if not report["attempts"]:
        lines.append("No attempts observed. Input usage is unknown.")
    return "\n".join(lines)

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
"""Compare two freshly verified downstream searches, keeping both native witnesses."""

from collections import defaultdict

from .release_expectations import ABSENT, GAPS
from .release_metadata import by_change, compare_builds, describe_changes
from .release_records import relative
from .release_variant import describe_variant

_VARIANT = ("architecture", "configuration", "slot")
_PROVIDER = ("repository", "producer", "element", *_VARIANT)
_BUILD = (
    *_PROVIDER,
    "source",
    "revision",
    "source_state",
    "release",
    "source_manifest_sha256",
    "run",
    "attempt",
    "key",
    "cas_tree",
)


def _identity(output, fields):
    return tuple(tuple(sorted(v.items())) if isinstance(v, dict) else v for v in (output.get(k) for k in fields))


def _same_provider(old, new):
    return _identity(old, _PROVIDER) == _identity(new, _PROVIDER)


def _paths(report):
    """Index terminal files. Never pick a producer based on transport equality."""
    result = {}
    for i, match in enumerate(report["matches"]):
        files = defaultdict(list)
        for j, path in enumerate(match["paths"]):
            last = path[-1]
            if "record" in last:
                target = report["assembly"]["history"][last["record"]]["to"]
                name, digest = target["path"], target["sha256"]
            else:
                name = last["path"]
                digest = report["outputs"][last["source"]]["transport"]["sha256"]
            files[name].append((digest, i, j))
        result[match["output"]] = files
    return result


def _witness(report, rows):
    if not rows:
        return None
    routes = []
    for _, i, j in rows:
        path = report["matches"][i]["paths"][j]
        routes.append(
            {
                "match": i,
                "path": j,
                "verified": all("record" in hop or hop.get("verified_input") for hop in path),
            }
        )
    return {"sha256": rows[0][0], "routes": routes}


def _route(report, route):
    return report["matches"][route["match"]]["paths"][route["path"]]


def _origins(report, witness, fields):
    # Compare complete verified chains, independently of traversal order and local IDs.
    return {
        tuple(_identity(report["outputs"][hop["source"]], fields) for hop in _route(report, route))
        for route in witness["routes"]
        if route["verified"]
    }


def _pairs(old, new):
    """Prefer stable paths. Only pair unique moves with identical bytes."""
    for name in sorted(old.keys() & new.keys()):
        yield name, name
    left, right = defaultdict(list), defaultdict(list)
    for files, other, by_digest in ((old, new, left), (new, old, right)):
        for name in sorted(files.keys() - other.keys()):
            by_digest[files[name][0][0]].append(name)
    for digest in sorted(left.keys() | right.keys()):
        a, b = left[digest], right[digest]
        if len(a) == len(b) == 1:
            yield a[0], b[0]
        else:
            for name in a:
                yield name, None
            for name in b:
                yield None, name


def _destinations(report):
    """Include intermediate hops even when a member filter hides their own matches."""
    history = report["assembly"]["history"]
    return {
        (hop["consumer"], history[hop["record"]]["to"]["path"])
        for match in report["matches"]
        for route in match["paths"]
        for hop in route
    }


def _destination_gaps(before, after, inventories):
    # A different, verified final writer can legitimately displace the selected
    # provider. An unrelated write to the same output cannot explain this file.
    for side, report, other in (("after", after, before), ("before", before, after)):
        delivered = {
            (row["consumer"], row["to"]["path"])
            for row in report["assembly"]["history"]
            if row["status"] == "delivered"
        }
        for key, path in sorted(_destinations(other) - delivered):
            if key not in report["outputs"]:
                continue
            paths = inventories[side].get(key) if inventories is not None else None
            if paths is None or path in paths:
                yield {
                    "reason": "unmapped-destination" if paths is not None else "missing-inventory",
                    "side": side,
                    "record": key,
                    "path": path,
                }


def _coverage(before, after):
    gaps = []
    for side, report in (("before", before), ("after", after)):
        if not report["coverage"]["complete"]:
            gaps.append(("partial-search", side))
        if not report["starts"]:
            gaps.append(("missing-start", side))
    old, new = before["outputs"], after["outputs"]
    for key in sorted(old.keys() - new.keys()):
        gaps.append(("missing-output", key))
    for key in sorted(old.keys() & new.keys()):
        if _identity(old[key], _VARIANT) != _identity(new[key], _VARIANT):
            gaps.append(("variant-drift", key))
    if "assembly" in before:
        a, b = before["assembly"], after["assembly"]
        for key in sorted(a["profiles"].keys() | b["profiles"].keys()):
            if key not in a["profiles"] or key not in b["profiles"] or a["profiles"][key] != b["profiles"][key]:
                gaps.append(("profile-drift", key))
        targets = {r["consumer"] for r in b["history"]}
        for key in sorted({r["consumer"] for r in a["history"]} - targets):
            gaps.append(("missing-plan", key))
    return gaps


def compare(
    before, after, *, selector, inventories=None, expectations=None, fail_on_new=False, forbidden=(), require_complete=False
):
    """A missing witness cannot resolve a policy violation."""
    forbidden = sorted(set(forbidden))
    for repo in forbidden:
        relative(repo, "forbidden provider")
    previous, current = _paths(before), _paths(after)
    gaps = _coverage(before, after)
    missing = list(_destination_gaps(before, after, inventories)) if "assembly" in before else []
    findings = []
    if expectations:
        # A required destination may also be reached by the opposite route.
        # Report it once, using the side's own inventory and final writer.
        checked = set()
        required_gaps = []
        for side, evidence in expectations.items():
            for item in evidence["paths"]:
                output, path, reason = item["output"], item["path"], item["reason"]
                checked.add((side, output, path))
                if reason in GAPS:
                    required_gaps.append({"reason": reason, "side": side, "record": output, "path": path})
                elif reason == ABSENT:
                    findings.append({"policy": ABSENT, "side": side, "output": output, "path": path})
        missing = [g for g in missing if (g["side"], g["record"], g["path"]) not in checked] + required_gaps
    unmapped = {(gap["record"], gap["path"]) for gap in missing}
    incompatible = {key for reason, key in gaps if reason in ("variant-drift", "profile-drift")}
    changes = []
    for key in sorted(previous.keys() | current.keys()):
        old, new = previous.get(key, {}), current.get(key, {})
        for src, dst in _pairs(old, new):
            a = _witness(before, old.get(src))
            b = _witness(after, new.get(dst))
            kinds = []
            missing_mapping = (key, src) in unmapped or (key, dst) in unmapped
            if missing_mapping or key in incompatible or any(
                hop["source"] in incompatible
                for report, witness in ((before, a), (after, b))
                if witness
                for route in witness["routes"]
                for hop in _route(report, route)
            ):
                kinds.append("missing-evidence")
            elif not a:
                kinds.append("new-file" if old else "new-consumer")
            elif not b:
                kinds.append("removed")
            else:
                if src != dst:
                    kinds.append("relocated")
                if a["sha256"] != b["sha256"]:
                    kinds.append("content-changed")
                left, right = (
                    _origins(before, a, _PROVIDER),
                    _origins(after, b, _PROVIDER),
                )
                if left and not right:
                    gaps.append(("lost-verification", key))
                    kinds.append("missing-evidence")
                elif left and right and left != right:
                    kinds.append("provider-changed")
                elif not left and right:
                    kinds.append("verification-added")
                if (
                    bool(left) == bool(right)
                    and a["sha256"] == b["sha256"]
                    and (
                        _identity(before["outputs"][key], _BUILD) != _identity(after["outputs"][key], _BUILD)
                        or _origins(before, a, _BUILD) != _origins(after, b, _BUILD)
                    )
                ):
                    kinds.append("provenance-changed")
            if a:
                a["file"] = src
            if b:
                b["file"] = dst
                providers = {hop[0] for chain in _origins(after, b, _PROVIDER) for hop in chain}
                for repo in sorted(providers.intersection(forbidden)):
                    findings.append(
                        {
                            "change": len(changes),
                            "policy": "forbidden-provider",
                            "repository": repo,
                        }
                    )
                if forbidden and not providers:
                    gaps.append(("unverified-provider", key))
            changes.append(
                {
                    "output": key,
                    "changes": kinds or ["unchanged"],
                    "before": a,
                    "after": b,
                }
            )

    # Finalize absence-based decisions only after checking coverage for every route.
    for i, item in enumerate(changes):
        if not item["before"] or not item["after"]:
            if gaps or missing:
                item["changes"] = ["missing-evidence"]
            elif fail_on_new and item["after"]:
                findings.append({"change": i, "policy": "new-inclusion"})
    invalid = any(
        bundle["status"] in ("rejected", "stale", "duplicate")
        for report in (before, after)
        for bundle in report["bundles"]
    )
    coverage_gaps = [{"reason": reason, "record": record} for reason, record in sorted(set(gaps))] + missing
    required = require_complete or fail_on_new or bool(forbidden)
    status = 2 if invalid or (required and coverage_gaps) else int(bool(findings))
    return {
        "format_version": 1,
        "query": "sbom-release-comparison",
        "selector": selector,
        **({"expectations": expectations} if expectations else {}),
        "before": before,
        "after": after,
        "changes": changes,
        **compare_builds(before, after, changes, same_provider=_same_provider),
        "coverage": {"complete": not coverage_gaps, "gaps": coverage_gaps},
        "policy": {
            "fail_on_new": fail_on_new,
            "forbidden": forbidden,
            "require_complete": require_complete,
            "findings": findings,
            "status": status,
        },
    }


def summary(result):
    policy = result["policy"]
    state = "complete" if result["coverage"]["complete"] else "missing evidence"
    yield f"Release comparison   {result['before']['relation']}   {state}   status {policy['status']}"
    yield "Manual producer associations. Verified imports check declared input bytes."
    if count := len(result.get("build_metadata", {}).get("changes", ())):
        yield f"Declared builds with differences or conflicts   {count}   Tool execution is unverified."
    for side in ("before", "after"):
        search = result[side]
        yield f"  {side}   {len(search['starts'])} starts   {len(search['matches'])} consumers   scope {search['scope_sha256']}"
        yield from describe_variant(search)
    for gap in result["coverage"]["gaps"]:
        location = f"   {gap['side']}   {gap['path']!r}" if "path" in gap else ""
        yield f"  {gap['reason']}   {gap['record']}{location}"
    for side in ("before", "after"):
        for gap in result[side]["coverage"]["gaps"]:
            yield f"  {side}   {gap['reason']}   {gap['record']}   {gap['path'] or ''!r}"
    for side, evidence in result.get("expectations", {}).items():
        for item in evidence["paths"]:
            if item["reason"] in GAPS or item["reason"] == ABSENT:
                continue
            detail = f"step {item['step']}" if "step" in item else item["generated"]["reason"]
            yield f"  {item['reason']}   {item['output']}   {side}   {item['path']!r}   {detail}"
    for finding in policy["findings"]:
        if finding["policy"] == ABSENT:
            yield f"  {ABSENT}   {finding['output']}   {finding['side']}   {finding['path']!r}"
        else:
            yield f"  {finding['policy']}   #{finding['change']}   {finding.get('repository', '')}"


def details(result, index, metadata=None):
    item = result["changes"][index]
    yield f"#{index}   {item['output']}   {', '.join(item['changes'])}"
    if metadata is None:
        metadata = by_change(result)
    yield from describe_changes(metadata.get(index, ()))
    for side in ("before", "after"):
        report = result[side]
        witness = item[side]
        if not witness:
            yield f"  {side}   no witness"
            continue
        yield f"  {side}   {witness['file']!r}   {witness['sha256']}"
        for route in witness["routes"]:
            hops = _route(report, route)
            yield f"    #/{side}/matches/{route['match']}/paths/{route['path']}"
            for hop in hops:
                source = report["outputs"][hop["source"]]
                if "record" in hop:
                    row = report["assembly"]["history"][hop["record"]]
                    location = f"{row['operation']} {row['from']['path']!r} -> {row['to']['path']!r}"
                    location += f"  step {row['step']}"
                    binding = row["from"]["input"]
                else:
                    location = repr(hop["path"])
                    binding = hop["verified_input"]
                proof = f"verified import {binding}" if binding else "bytes only"
                yield (
                    f"    {hop['source']}   {source['repository']}   {source['revision']}   "
                    f"{source['release']}   {source['architecture']}   {source['configuration']}   "
                    f"{source['run']}/{source['attempt']}"
                )
                yield f"      -> {hop['consumer']}   {location}   {proof}"
        output = report["outputs"][item["output"]]
        yield (
            f"    {output['repository']}   {output['revision']}   {output['release']}   "
            f"{output['architecture']}   {output['configuration']}   {output['run']}/{output['attempt']}"
        )


def render(result):
    lines = list(summary(result))
    metadata = by_change(result)
    for i in range(len(result["changes"])):
        lines.extend(details(result, i, metadata))
    return "\n".join(lines)

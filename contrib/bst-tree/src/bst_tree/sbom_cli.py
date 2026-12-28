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
"""Inspect a final image without executing target programs."""

import json
import sys
from contextlib import ExitStack

from .cli_common import command
from .sbom import analyze
from .sbom_diff import compare, read_baseline
from .sbom_spdx import export_spdx


def configure(parser):
    parser.description = "Inventory a final image and explain archive and ELF dependency evidence offline."
    parser.add_argument("--image", required=True, metavar="TAR", help="Final image archive to inventory")
    parser.add_argument("--elf", metavar="JSON", help="bst-elf report for that same archive (- reads stdin)")
    parser.add_argument(
        "--link",
        action="append",
        default=[],
        nargs=2,
        metavar=("OUTPUT", "MAP"),
        help="Bind an original link output to its GNU ld or ELF LLD map (repeatable)",
    )
    parser.add_argument(
        "--archive",
        action="append",
        default=[],
        nargs=2,
        metavar=("MAP_PATH", "FILE"),
        help="Bind an exact archive name from a map to a local ar file (repeatable)",
    )
    parser.add_argument(
        "--transform",
        action="append",
        default=[],
        nargs=3,
        metavar=("KIND", "BEFORE", "AFTER"),
        help="Declare a strip or objcopy step using both files (repeatable)",
    )
    parser.add_argument("--trace", metavar="JSONL", help="Build journal with archive opens for a single --link")
    parser.add_argument("--consumer", metavar="ELEMENT", help="Exact build element to review with --trace")
    query = parser.add_mutually_exclusive_group()
    query.add_argument("--provider", metavar="SHA256", help="Find shipped consumers of a file digest")
    query.add_argument("--file", metavar="PATH", help="Explain origins of an image file")
    query.add_argument("--baseline", metavar="JSON", help="Compare against a saved bst-sbom JSON report")
    parser.add_argument("--check", action="store_true", help="With --baseline, exit 1 for new unresolved requirements")
    parser.add_argument("--format", choices=("text", "json", "spdx-json"), default="text")


def render_comparison(diff):
    lines = [f"Baseline SHA-256   {diff['baseline_sha256']}"]
    for field in ("added", "removed", "modified"):
        for item in diff[field]:
            path = item["path"] if field == "modified" else item
            lines.append(f"  {field}   {path!r}")
    changes = diff["requirements"]
    if changes is None:
        lines.append("ELF comparison unavailable — " + ", ".join(diff["gaps"]))
    else:
        lines.append(
            f"New unresolved   {len(changes['new_unresolved'])}   persistent   {changes['persistent_unresolved']}"
        )
        for field in ("new_unresolved", "resolved", "removed_unresolved", "changed_providers"):
            for row in changes[field]:
                lines.append(
                    f"  {field}   root {row['root']!r}   {row['consumer']!r}   {row['kind']} {row['needed']!r}"
                    f"   inherited {row['inherited_rpath']!r}   {row['before']!r} -> {row['after']!r}"
                )
    return lines


def render(report):
    files = report["files"]
    coverage = report["coverage"]
    lines = [
        f"Inventory SHA-256   {report['inventory_sha256']}",
        f"Image   {len(files)} files and links   {len(report['members'])} mapped archive members",
        (
            f"ELF roots without audit   {len(coverage['unaudited'])}   unresolved requirements   {coverage['unresolved']}"
            f"   unmatched members   {coverage['unmatched_members']}"
        ),
    ]
    if coverage["elf"] is not None and not coverage["elf"]["complete"]:
        lines.append("Incomplete bst-elf coverage")
    if "comparison" in report:
        return "\n".join(lines + render_comparison(report["comparison"]))
    selection = report.get("selection")
    if not selection:
        for row in files:
            label = row.get("sha256", row.get("target", ""))
            lines.append(f"  {row['path']!r}   {row['type']}   {label!r}")
    else:
        if not selection["matches"]:
            lines.append("No matching image files with recorded evidence.")
        for match in selection["matches"]:
            lines.append(f"  {match['path']!r}")
            for edge in match["edges"]:
                kind, ref = edge["kind"], edge["ref"]
                if kind == "member":
                    member = report["members"][ref]
                    kind = f"{member['archive']!r}({member['member']!r})"
                elif kind == "requirement":
                    dep = report["requirements"][ref]
                    kind = f"{dep['kind']} {dep['needed']!r}"
                elif kind == "transform":
                    kind = report["transforms"][ref]["kind"]
                lines.append(f"    {kind}   {edge['from']!r} -> {edge['to']!r}")
    for row in report["requirements"]:
        if selection and selection["file"] and row["root"] != selection["file"]:
            continue
        if not selection or row["status"] != "resolved":
            candidates = ", ".join(repr(c["path"]) for c in row["candidates"])
            lines.append(
                f"  root {row['root']!r}   {row['consumer']!r}   {row['kind']} {row['needed']!r}"
                f"   {row['status']}   {candidates}"
            )
    for row in report["members"]:
        if not selection or row["status"] != "matched":
            lines.append(f"  {row['archive']!r}({row['member']!r})   {row['status']}   {row['output_sha256']}")
    if "trace" in report:
        trace = report["trace"]
        lines.append(f"Archive opens by {trace['consumer']!r} in run {trace['run_id']!r}")
        for item in trace["attempts"]:
            lines.append(f"  Attempt {item['attempt']}   {item['status']}   coverage {item['coverage']}")
            for event in item["opens"]:
                lines.append(f"    {event['path']!r}   provider {event['provider']!r}")
    lines.append("Maps and transformations are supplied evidence. Runtime loading was not observed.")
    return "\n".join(lines)


def run(args):
    if args.archive and not args.link:
        raise ValueError("--archive requires --link")
    if args.check and not args.baseline:
        raise ValueError("--check requires --baseline")
    spdx = args.format == "spdx-json"
    if spdx and (args.file or args.provider or args.baseline):
        raise ValueError("SPDX exports the full image. Use text or json for queries and comparisons")
    if args.baseline:
        with open(args.baseline, "rb") as stream:
            baseline = read_baseline(stream)
    with ExitStack() as stack:
        stream = None
        if args.elf:
            stream = sys.stdin.buffer if args.elf == "-" else stack.enter_context(open(args.elf, "rb"))
        report = analyze(
            args.image,
            trace=stack.enter_context(open(args.trace, "rb")) if args.trace else None,
            consumer=args.consumer,
            elf=stream,
            links=args.link,
            archives=args.archive,
            transforms=args.transform,
            filename=args.file,
            provider=args.provider,
            include_sha1=spdx,
        )
    status = 0
    if args.baseline:
        diff = report["comparison"] = compare(baseline, report)
        if args.check:
            status = 2 if diff["gaps"] else int(bool(diff["requirements"]["new_unresolved"]))
    if spdx:
        report = export_spdx(report)
    print(render(report) if args.format == "text" else json.dumps(report, indent=2, sort_keys=True))
    return status


def main(argv=None):
    return command("bst-sbom", configure, run, argv)

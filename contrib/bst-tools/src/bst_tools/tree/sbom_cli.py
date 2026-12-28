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

from bst_tools.core import cli
from bst_tools.core.cli import positive_int
from bst_tools.core.json_input import Budget
from bst_tools.elf.analysis import MAX_CONTEXTS, MAX_ELF_SIZE, load_profile

from . import hints, sbom_hints
from .cli_common import command
from .sbom import analyze
from .sbom_diff import compare, read_baseline
from .sbom_search import read_report, search
from .sbom_spdx import export_spdx


def configure(parser):
    parser.description = "Inventory a final image and explain archive and ELF dependency evidence offline."
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--image", action="append", metavar="TAR", help="Final archive, repeat for cross-image search")
    source.add_argument(
        "--report",
        nargs=2,
        action="append",
        metavar=("NAME", "JSON"),
        help="Search a named bst-sbom JSON inventory (repeatable)",
    )
    parser.add_argument(
        "--elf",
        action="append",
        default=[],
        metavar="JSON",
        help="bst-elf report for that same archive (- reads stdin)",
    )
    direct = parser.add_argument_group("Direct ELF analysis")
    direct.add_argument(
        "--analyze-elf", action="store_true", help="Resolve ELF dependencies in each image (requires bst-tools[elf])"
    )
    direct.add_argument("--elf-owner", help="Label for the final archive (default: image.bst)")
    direct.add_argument(
        "--elf-root",
        "--path",
        action="append",
        metavar="PATH",
        help="Audit a specific ELF root and its dependencies (repeatable)",
    )
    direct.add_argument("--profile", help="bst-elf loader profile JSON")
    direct.add_argument(
        "--library-path", action="append", metavar="DIR", help="Additional target library directory (repeatable)"
    )
    direct.add_argument(
        "--max-elf-size", type=positive_int, metavar="BYTES", help="Per-file ELF limit (default: 512 MiB)"
    )
    direct.add_argument(
        "--max-contexts", type=positive_int, help="Limit ELF resolution contexts per image (default: 10000)"
    )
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
    parser.add_argument(
        "--lto",
        action="append",
        default=[],
        nargs=2,
        metavar=("OUTPUT", "RESOLUTIONS"),
        help="LLVM resolution.txt or GCC .res for a --link output",
    )
    parser.add_argument(
        "--script",
        action="append",
        default=[],
        nargs=2,
        metavar=("OUTPUT", "SCRIPT"),
        help="Inspect a library linker script for a --link output (repeatable)",
    )
    parser.add_argument("--trace", metavar="JSONL", help="Build journal with archive opens for a single --link")
    parser.add_argument("--consumer", metavar="ELEMENT", help="Exact build element to review with --trace")
    query = parser.add_mutually_exclusive_group()
    query.add_argument("--provider", metavar="SHA256", help="Find shipped consumers of a file digest")
    query.add_argument("--file", metavar="PATH", help="Explain origins of an image file")
    query.add_argument(
        "--needed", metavar="NAME", help="Search for an exact ELF requirement, including unresolved ones"
    )
    query.add_argument("--baseline", metavar="JSON", help="Compare against a saved bst-sbom JSON report")
    cli.check_argument(parser, "new unresolved requirements (requires --baseline)")
    cli.output_options(parser, ("text", "json", "spdx-json"))
    hints.configure(parser)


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


def _render_matches(lines, group, matches, report):
    for match in matches:
        lines.append(f"  {group}   {match['path']!r}")
        if "needed" in match:
            candidates = [row["path"] for row in match["candidates"]]
            lines.append(
                f"    root {match['root']!r}   {match['kind']} {match['needed']!r}   {match['status']}   {candidates!r}"
            )
        for edge in match.get("edges", []):
            kind, ref = edge["kind"], edge["ref"]
            if kind == "member":
                member = edge.get("evidence") or report["members"][ref]
                kind = f"{member['archive']!r}({member['member']!r})"
                if "lto_symbols" in member:
                    kind += f" LTO {member['lto_symbols']!r}"
            elif kind == "requirement":
                dep = edge.get("evidence") or report["requirements"][ref]
                kind = f"{dep['kind']} {dep['needed']!r}"
            elif kind == "transform":
                step = edge.get("evidence") or report["transforms"][ref]
                kind = f"{step['kind']} {step['status']}"
            lines.append(f"    {kind}   {edge['from']!r} -> {edge['to']!r}")


def _render_coverage(coverage):
    lines = [
        (
            f"ELF roots without audit   {len(coverage['unaudited'])}   unresolved requirements   {coverage['unresolved']}"
            f"   unmatched members   {coverage['unmatched_members']}"
        )
    ]
    if coverage["elf"] is None:
        lines.append("ELF analysis absent. Use --analyze-elf or --elf JSON.")
    elif not coverage["elf"]["complete"]:
        lines.append("Incomplete bst-elf coverage")
    for field in ("ambiguous_outputs", "lto_gaps", "script_gaps"):
        if coverage.get(field):
            lines.append(f"{field}   {coverage[field]}")
    return lines


def render(report):
    if report["query"] == "sbom-search":
        lines = []
        for image in report["images"]:
            lines.append(f"Image {image['name']!r}   {image['inventory_sha256']}")
            lines.extend(_render_coverage(image["coverage"]))
            if not image["matches"]:
                lines.append("No matching image files with recorded evidence.")
            for group in ("matches", "possible"):
                _render_matches(lines, group, image[group], image)
        return "\n".join(lines)
    files = report["files"]
    coverage = report["coverage"]
    lines = [
        f"Inventory SHA-256   {report['inventory_sha256']}",
        f"Image   {len(files)} files and links   {len(report['members'])} mapped archive members",
        *_render_coverage(coverage),
    ]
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
        for group in ("matches", "possible"):
            _render_matches(lines, group, selection[group], report)
    for row in report["transforms"]:
        if row["status"] == "ambiguous":
            lines.append(f"  ambiguous {row['kind']}   {row['before']} -> {row['after']}")
    for row in report["lto"]:
        lines.append(f"  LTO   {row.get('archive')!r}({row.get('member')!r})   {row.get('symbol')!r}   {row['status']}")
    for script in report["scripts"]:
        for item in script["inputs"]:
            lines.append(
                f"  script {script['script_sha256']}   {item['directives']!r}   {item['input']!r}   {item['status']}"
            )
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


def _inventories(args, budget):
    if args.report:
        for name, path in args.report:
            yield name, read_report(path, budget)
        return
    if args.elf and len(args.elf) != len(args.image):
        raise ValueError("Supply one --elf per --image in the same order, or omit all ELF reports")
    if args.elf.count("-") > 1:
        raise ValueError("Only one ELF report may use stdin")
    options = None
    if args.analyze_elf:
        options = {
            "profile": load_profile(args.profile, args.library_path or ()),
            "roots": args.elf_root or (),
            "max_elf_size": args.max_elf_size or MAX_ELF_SIZE,
            "max_contexts": args.max_contexts or MAX_CONTEXTS,
        }
    for index, image in enumerate(args.image):
        with ExitStack() as stack:
            stream = None
            if args.elf:
                path = args.elf[index]
                stream = sys.stdin.buffer if path == "-" else stack.enter_context(open(path, "rb"))
            report = analyze(
                image,
                trace=stack.enter_context(open(args.trace, "rb")) if args.trace else None,
                consumer=args.consumer,
                elf=stream,
                budget=budget,
                elf_options=options,
                elf_owner=args.elf_owner or "image.bst",
                links=args.link,
                archives=args.archive,
                transforms=args.transform,
                lto=args.lto,
                scripts=args.script,
                filename=args.file if len(args.image) == 1 else None,
                provider=args.provider if len(args.image) == 1 else None,
                include_sha1=args.format == "spdx-json",
            )
        yield image, report


def run(args):
    if args.analyze_elf and (args.elf or args.report):
        raise ValueError("--analyze-elf requires --image and cannot be combined with --elf or --report")
    if not args.analyze_elf and any(
        v is not None
        for v in (args.profile, args.library_path, args.elf_root, args.elf_owner, args.max_elf_size, args.max_contexts)
    ):
        raise ValueError("ELF loader and root options require --analyze-elf")
    if args.elf_owner == "":
        raise ValueError("--elf-owner must be nonempty")
    if args.archive and not args.link:
        raise ValueError("--archive requires --link")
    if args.check and not args.baseline:
        raise ValueError("--check requires --baseline")
    spdx = args.format == "spdx-json"
    multi = bool(args.report) or len(args.image) > 1
    if multi and (
        args.link or args.trace or args.consumer or args.transform or args.script or args.lto or args.baseline
    ):
        raise ValueError("Bind evidence to each image separately, then search with --report NAME JSON")
    if args.report and args.elf:
        raise ValueError("--report uses the saved ELF evidence")
    if spdx and (multi or args.file or args.provider or args.baseline or args.needed is not None):
        raise ValueError("SPDX exports a single full image. Use text or json for queries and comparisons")
    budget = Budget()
    if args.baseline:
        with open(args.baseline, "rb") as stream:
            baseline = read_baseline(stream, budget)
    reports = _inventories(args, budget)
    notes = []
    if hints.enabled(args):
        reports = sbom_hints.collect(args, reports, notes)
    if multi or args.needed is not None:
        report = search(reports, provider=args.provider, filename=args.file, needed=args.needed)
    else:
        _, report = next(reports)
    status = 0
    if args.baseline:
        diff = report["comparison"] = compare(baseline, report)
        if args.check:
            status = cli.check_status(args, lambda: diff["requirements"]["new_unresolved"], incomplete=bool(diff["gaps"]))
    if spdx:
        report = export_spdx(report)
    print(render(report) if args.format == "text" else json.dumps(report, indent=2, sort_keys=True))
    sbom_hints.show(notes)
    return status


def main(argv=None):
    return command("bst-sbom", configure, run, argv)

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
from contextlib import ExitStack, contextmanager
from pathlib import Path

from bst_tools.core import cli
from bst_tools.core.cli import positive_float, positive_int
from bst_tools.core.json_input import BATCH_LIMIT, DOCUMENT_LIMIT, Budget
from bst_tools.elf.analysis import MAX_CONTEXTS, MAX_ELF_SIZE, load_profile

from . import hints, release_args, sbom_hints
from .cli_common import command
from .sbom import analyze
from .sbom_diff import compare, read_baseline
from .sbom_search import read_report, search
from .sbom_spdx import export_spdx


def configure(parser):
    parser.description = "Inventory images, explain dependencies and verify portable releases offline."
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--image", action="append", metavar="TAR", help="Final archive, repeat for cross-image search")
    source.add_argument(
        "--report",
        nargs=2,
        action="append",
        metavar=("NAME", "JSON"),
        help="Search a named bst-sbom JSON inventory (repeatable)",
    )
    source.add_argument(
        "--export-release",
        nargs=2,
        metavar=("SPEC", "DIR"),
        help="Publish a new offline release directory from a producer JSON spec",
    )
    source.add_argument("--validate-release", metavar="DIR", help="Check a portable release and its native reports")
    source.add_argument("--containment", metavar="DIR", help="Trace intact archive members in a release directory")
    source.add_argument("--make-scope", action="store_true", help="Print portable JSON pins for the supplied bundles")
    source.add_argument("--release-scope", metavar="JSON", help="Search a pinned cross-repository collection offline")
    parser.add_argument(
        "--index", metavar="DB", help="Reuse verified local postings with --report, --containment or --release-scope"
    )
    parser.add_argument("--index-stats", action="store_true", help="Print index counters as JSON on stderr")
    scope = parser.add_argument_group("Release search")
    scope.add_argument(
        "--bundle", nargs=2, action="append", metavar=("ID", "DIR"), help="Local release directory (repeatable)"
    )
    release_args.configure(parser, source)
    start = scope.add_mutually_exclusive_group()
    release_args.selectors(start)
    start.add_argument(
        "--source-revision", nargs=2, metavar=("REPO", "REV"), help="Select a repository and full revision"
    )
    scope.add_argument(
        "--destination", metavar="PATH", help="Trace a shipped path upstream, optionally within --output"
    )
    scope.add_argument("--upstream", action="store_true", help="Follow inputs toward producers")
    scope.add_argument(
        "--relation",
        choices=("all", "declared", "verified", "build-use", "contained", "assembled"),
        help="Limit release evidence",
    )
    scope.add_argument("--assembly", metavar="JSON", help="Replay an ordered packaging manifest bound to this scope")
    scope.add_argument("--source-path", metavar="PATH", help="Start at this file inside the selected source output")
    scope.add_argument("--member", metavar="NAME", help="Require a matched ar member in an assembly route")
    scope.add_argument(
        "--control-artifact",
        nargs=2,
        action="append",
        metavar=("ID:OUTPUT", "TAR"),
        help="Compare an uninstrumented archive with this assembly output",
    )
    trace = parser.add_argument_group("Archive containment")
    direction = trace.add_mutually_exclusive_group()
    direction.add_argument("--contents-of", metavar="OUTPUT", help="Descend into embedded outputs")
    direction.add_argument("--containers-of", metavar="OUTPUT", help="Find enclosing archives, nearest first")
    trace.add_argument("--to-output", metavar="OUTPUT", help="Only show paths reaching this output's bytes")
    trace.add_argument(
        "--scan-nested", action="store_true", help="Inspect nested tar bytes from explicit --artifact files"
    )
    trace.add_argument("--max-depth", type=positive_int, metavar="N", help="Maximum hops (default 16, up to 64)")
    trace.add_argument(
        "--max-entries", type=positive_int, metavar="N", help="Shared file and header limit (default 100000)"
    )
    trace.add_argument(
        "--max-expanded-bytes", type=positive_int, metavar="N", help="Shared scan byte limit (default 128 MiB)"
    )
    trace.add_argument(
        "--max-paths", type=positive_int, metavar="N", help="Path and frontier limit (default 100, up to 1000)"
    )
    trace.add_argument("--timeout", type=positive_float, metavar="SECONDS", help="Traversal time (default 30)")
    release = parser.add_argument_group("Release bindings")
    release.add_argument(
        "--artifact",
        nargs=2,
        metavar=("OUTPUT", "TAR"),
        action="append",
        default=[],
        help="Capture or recheck one output archive (repeat for every output on export)",
    )
    release.add_argument(
        "--attach-report",
        nargs=2,
        metavar=("OUTPUT", "JSON"),
        action="append",
        default=[],
        help="Bind or recheck an external native report by digest without publishing its contents",
    )
    release.add_argument(
        "--verify-input",
        nargs=2,
        metavar=("INPUT", "FILE"),
        action="append",
        default=[],
        help="Check the bytes of a declared import (repeatable)",
    )
    release.add_argument(
        "--input-trace",
        nargs=2,
        action="append",
        default=[],
        metavar=("INPUT", "JOURNAL"),
        help="Bind or recheck a staged input read or execution in a local bst-trace journal",
    )
    release.add_argument("--expect-manifest", metavar="SHA256", help="Require a trusted manifest digest on validation")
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
    parser.add_argument("--native-output", metavar="FILE", help="Save the referenced native inventory alongside SPDX (new file)")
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
        lines.append(
            f"  LTO   {row.get('archive')!r}({row.get('member')!r})   {row.get('symbol')!r}   {row['status']}"
        )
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


def _inventories(args, budget, index_db=None):
    if args.report:
        for name, path in args.report:
            if index_db:
                yield name, index_db.native(name, path, budget, args.provider, args.file)
            else:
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


_CONTAINMENT = {
    "contents_of",
    "containers_of",
    "to_output",
    "scan_nested",
    "max_depth",
    "max_entries",
    "max_expanded_bytes",
    "max_paths",
    "timeout",
}


def _only(args, allowed):
    if args.format == "spdx-json" or any(
        v is not None and v is not False and v != [] for k, v in vars(args).items() if k not in allowed
    ):
        raise ValueError("Incompatible options for this release query")


def _containment(args):
    from .containment import query
    from .containment import render as render_paths

    _only(
        args, _CONTAINMENT | {"index", "index_stats", "containment", "artifact", "expect_manifest", "format", "hints"}
    )
    if args.contents_of is None and args.containers_of is None:
        raise ValueError("--containment requires --contents-of or --containers-of")
    if args.scan_nested != bool(args.artifact):
        raise ValueError("Nested scanning requires both --scan-nested and --artifact OUTPUT TAR")
    limits = _limits(args)
    reverse = args.containers_of is not None
    with _index(args) as index:
        result = query(
            args.containment,
            args.containers_of if reverse else args.contents_of,
            reverse=reverse,
            target=args.to_output,
            artifacts=args.artifact,
            expected=args.expect_manifest,
            limits=limits,
            index=index,
        )
    print(json.dumps(result, indent=2, sort_keys=True) if args.format == "json" else render_paths(result))
    return 0


def _limits(args):
    from .nested_tar import Limits

    if (args.max_depth or 0) > 64 or (args.max_paths or 0) > 1000:
        raise ValueError("Containment limits are at most 64 hops and 1000 paths")
    return Limits(
        **{
            key.removeprefix("max_"): value
            for key, value in vars(args).items()
            if key in _CONTAINMENT and (key.startswith("max_") or key == "timeout") and value is not None
        }
    )


_SCOPE = {
    "bundle",
    "assembly",
    "source_path",
    "member",
    "control_artifact",
    "from_release",
    "output",
    "source_revision",
    "element",
    "digest",
    "relation",
    "destination",
    "upstream",
}


def _scope(args):
    from .release import encode_record
    from .release_scope import make_scope
    from .release_search import query
    from .release_search import render as render_search

    allowed = {"bundle", "format", "hints"}
    if args.make_scope:
        _only(args, allowed | {"make_scope"})
        sys.stdout.write(encode_record(make_scope(args.bundle)).decode("ascii"))
        return 0
    _only(
        args,
        allowed
        | _SCOPE
        | {
            "index",
            "index_stats",
            "release_scope",
            "attach_report",
            "input_trace",
            "max_entries",
            "max_depth",
            "max_paths",
            "timeout",
        },
    )
    if not any(
        v is not None
        for v in (args.from_release, args.output, args.source_revision, args.element, args.digest, args.destination)
    ):
        raise ValueError("Select --from-release, --output, --source-revision, --element, --digest or --destination")
    with _index(args) as index:
        result = query(
            args.release_scope,
            args.bundle or (),
            from_release=args.from_release,
            assembly=args.assembly,
            source_path=args.source_path,
            member=args.member,
            attachments=args.attach_report,
            traces=args.input_trace,
            controls=args.control_artifact or (),
            output=args.output,
            source_revision=args.source_revision,
            element=args.element,
            digest=args.digest,
            destination=args.destination,
            upstream=args.upstream,
            relation=args.relation,
            limits=_limits(args),
            index=index,
        )
    print(json.dumps(result, indent=2, sort_keys=True) if args.format == "json" else render_search(result))
    return 0


def _release(args):
    from .release import encode_record, export_release, validate_release

    allowed = {
        "export_release",
        "validate_release",
        "artifact",
        "attach_report",
        "verify_input",
        "input_trace",
        "expect_manifest",
        "format",
        "hints",
    }
    _only(args, allowed)
    options = {
        "artifacts": args.artifact,
        "attachments": args.attach_report,
        "inputs": args.verify_input,
        "traces": args.input_trace,
    }
    if args.export_release:
        if args.expect_manifest is not None:
            raise ValueError("--expect-manifest requires --validate-release")
        manifest, digest = export_release(*args.export_release, **options)
    else:
        manifest, digest = validate_release(args.validate_release, expected=args.expect_manifest, **options)
    if args.format == "json":
        sys.stdout.write(encode_record(manifest).decode("ascii"))
    else:
        print(f"Release {manifest['release']}   manifest SHA-256 {digest}")
        print("Producer metadata and CAS identities are manual assertions.")
        builds = {b["id"]: b for b in manifest["builds"]}
        for output in manifest["outputs"]:
            build = builds[output["build"]]
            print(f"  {output['id']}  {build['repository']}  {build['architecture']}  {output['slot']}")
            print(f"    archive {output['transport']['sha256']} ({output['transport']['size']} bytes)")
            print(f"    report  {output['report']['sha256']}.json")
            if "attachment" in output:
                print(f"    external report  {output['attachment']['binding']}")
        for row in manifest["inputs"]:
            print(f"  input {row['id']}  {row['status']} at publication")
    if hints.enabled(args):
        if args.export_release:
            hints.suggest(
                "Recheck the release against this digest",
                "bst-sbom",
                "--validate-release",
                hints.filename(args.export_release[1]),
                "--expect-manifest",
                digest,
            )
        else:
            print(
                "Release validation checks bundled reports. Supply --artifact OUTPUT TAR to rescan a local archive.",
                file=sys.stderr,
            )
    return 0


@contextmanager
def _index(args):
    if args.index is None:
        yield None
        return
    from .sbom_index import open_index

    target = Path(args.index).resolve()
    roots = [directory for _, directory in args.bundle or ()]
    if args.containment:
        roots.append(args.containment)
    if any(target.is_relative_to(Path(root).resolve()) for root in roots):
        raise ValueError("Keep the local index outside release directories")
    kind = "native" if args.report else "release"
    with open_index(args.index, kind) as index:
        yield index
    if args.index_stats:
        print(json.dumps(index.stats, sort_keys=True), file=sys.stderr)


def run(args):
    if args.native_output is not None and (args.format != "spdx-json" or not args.image):
        raise ValueError("--native-output requires --image and --format spdx-json")
    if args.index_stats and args.index is None:
        raise ValueError("--index-stats requires --index DB")
    if args.index is not None and not (args.report or args.release_scope or args.containment):
        raise ValueError("--index requires --report, --release-scope or --containment")
    if args.compare_releases:
        from .release_compare import render as render_changes

        _only(args, release_args.OPTIONS | release_args.POLICIES | set(release_args.SELECTORS) | {
            "compare_releases", "format", "hints", "relation", "member", "source_path",
            "max_entries", "max_paths", "max_depth", "timeout",
        })
        result = release_args.comparison(args, limits=_limits)
        print(json.dumps(result, indent=2, sort_keys=True) if args.format == "json" else render_changes(result))
        return result["policy"]["status"]
    if any(getattr(args, k) for k in release_args.OPTIONS | release_args.POLICIES):
        raise ValueError("Comparison options require --compare-releases")
    if args.make_scope or args.release_scope is not None:
        return _scope(args)
    if any(getattr(args, k) is not None and getattr(args, k) is not False for k in _SCOPE):
        raise ValueError("Release search options require --release-scope or --make-scope")
    if args.containment is not None:
        return _containment(args)
    if any(getattr(args, k) is not None and getattr(args, k) is not False for k in _CONTAINMENT):
        raise ValueError("Containment options require --containment DIR")
    if args.export_release or args.validate_release is not None:
        return _release(args)
    if (
        args.artifact
        or args.attach_report
        or args.verify_input
        or args.input_trace
        or args.expect_manifest is not None
    ):
        raise ValueError("Release bindings require --export-release or --validate-release")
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
    with _index(args) as index:
        reports = _inventories(args, budget, index)
        notes = []
        if hints.enabled(args):
            reports = sbom_hints.collect(args, reports, notes)
        if multi or args.needed is not None:
            report = search(reports, provider=args.provider, filename=args.file, needed=args.needed)
        else:
            _, report = next(reports)
        if args.report:
            report["limits"] = {"document_bytes": DOCUMENT_LIMIT, "aggregate_bytes": BATCH_LIMIT}
    status = 0
    if args.baseline:
        diff = report["comparison"] = compare(baseline, report)
        if args.check:
            status = cli.check_status(
                args, lambda: diff["requirements"]["new_unresolved"], incomplete=bool(diff["gaps"])
            )
    if spdx:
        from .release import encode_record

        native = encode_record(report)
        report = export_spdx(report, native)
        if args.native_output is not None:
            with open(args.native_output, "xb") as stream:
                stream.write(native)
    print(render(report) if args.format == "text" else json.dumps(report, indent=2, sort_keys=True))
    sbom_hints.show(notes)
    return status


def main(argv=None):
    return command("bst-sbom", configure, run, argv)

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
"""Release publication, validation, containment, cross-repository queries and CI."""

import json
import sys

from . import hints, release_args
from .release_review import search_limits
from .sbom_index_cli import query_index


def configure(parser, source):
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
    release_args.traversal_options(trace, nested=True)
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


_CONTAINMENT = {
    "contents_of",
    "containers_of",
    "to_output",
    "scan_nested",
    *release_args.LIMITS,
    "max_expanded_bytes",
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
    with query_index(args) as index:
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
    return search_limits(
        **{key: getattr(args, key) for key in release_args.LIMITS},
        max_expanded_bytes=args.max_expanded_bytes,
    )


_SCOPE = {
    "bundle",
    "assembly",
    "source_path",
    "member",
    "control_artifact",
    "from_release",
    "output",
    "cas_variant",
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
            *release_args.LIMITS,
        },
    )
    selectors = (*release_args.SELECTORS, "source_revision", "cas_variant", "destination")
    if all(getattr(args, name) is None for name in selectors):
        raise ValueError(
            "Select --from-release, --output, --source-revision, --element, --digest, --cas-variant or --destination"
        )
    variant = release_args.bind_variant(args.cas_variant, args.timeout)
    with query_index(args) as index:
        result = query(
            args.release_scope,
            args.bundle or (),
            from_release=args.from_release,
            cas_variant=variant,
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


def _comparison(args):
    from .release_compare import render

    _only(args, release_args.COMPARISON | {"compare_releases", "format", "hints"})
    result = release_args.comparison(args)
    print(json.dumps(result, indent=2, sort_keys=True) if args.format == "json" else render(result))
    return result["policy"]["status"]


def select_handler(args):
    """Reject stray release flags before falling back to an inventory query."""
    if args.compare_releases:
        return _comparison
    if any(getattr(args, k) for k in release_args.OPTIONS | release_args.POLICIES):
        raise ValueError("Comparison options require --compare-releases")
    if args.make_scope or args.release_scope is not None:
        return _scope
    if any(getattr(args, k) is not None and getattr(args, k) is not False for k in _SCOPE):
        raise ValueError("Release search options require --release-scope or --make-scope")
    if args.containment is not None:
        return _containment
    if any(getattr(args, k) is not None and getattr(args, k) is not False for k in _CONTAINMENT):
        raise ValueError("Containment options require --containment DIR")
    if args.export_release or args.validate_release is not None:
        return _release
    if (
        args.artifact
        or args.attach_report
        or args.verify_input
        or args.input_trace
        or args.expect_manifest is not None
    ):
        raise ValueError("Release bindings require --export-release or --validate-release")
    return None

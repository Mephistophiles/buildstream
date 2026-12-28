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
"""Standalone artifact-aware ELF inspector, with explicit target-root search rules."""

import argparse
import json
import re
import sys
import tarfile

from ruamel.yaml.error import YAMLError

from bst_tools import artifacts
from bst_tools.core.paths import normalize_path as path_name
from bst_tools.core.cli import positive_int as positive, positive_float as seconds
from bst_tools.core.process import CommandRunner
from bst_tools.core.project import Project
from .resolve import Resolver, load_profile


def parser():
    p = argparse.ArgumentParser(
        prog="bst-elf",
        description="Read ELF dependencies and BuildStream owners without executing target code.",
        epilog="Example: bst-elf product.bst --path /usr/bin/app --json --check. "
        "Checkout may retrieve missing data; no builds or integration commands run. "
        "Resolution uses an explicit target-root model, not the host dynamic loader.",
    )
    p.add_argument("targets", nargs="*", metavar="TARGET")
    p.add_argument("-C", "--directory", help="BuildStream project directory")
    p.add_argument("--option", nargs=2, action="append", default=[], metavar=("NAME", "VALUE"))
    p.add_argument(
        "--deps", choices=("none", "run", "build", "all"), default="run", help="Selected artifact scope (default: run)"
    )
    p.add_argument(
        "--archive",
        nargs=2,
        action="append",
        default=[],
        metavar=("OWNER", "TAR"),
        help="Offline archive input; repeatable, replaces live targets",
    )
    p.add_argument(
        "--path",
        action="append",
        default=[],
        help="ELF root path in the target filesystem; recurse through resolved NEEDED entries",
    )
    p.add_argument("--profile", help="JSON search profile; default directories /lib and /usr/lib")
    p.add_argument(
        "--library-path",
        action="append",
        default=[],
        metavar="DIR",
        help="Explicit target-root library directory; repeatable, no host environment lookup",
    )
    p.add_argument(
        "--expect-machine", metavar="EM_NAME", help="Report unexpected ELF e_machine values, e.g. EM_AARCH64"
    )
    p.add_argument("--max-elf-size", type=positive, default=512 * 1024 * 1024, metavar="BYTES")
    p.add_argument("--max-contexts", type=positive, default=10000)
    p.add_argument(
        "--timeout", type=seconds, default=120, metavar="SECONDS", help="Timeout per bst invocation (default: 120)"
    )
    p.add_argument("--format", choices=("text", "json"), default="text")
    p.add_argument("--json", dest="format", action="store_const", const="json")
    p.add_argument("--check", action="store_true", help="Exit 1 for findings; incomplete/error always exits 2")
    artifacts.cas_arguments(p)
    return p


def project_library_path(project, targets):
    """Read resolved target environments, never the invoking host environment."""
    paths = []
    for record in project.report(targets, ("name", "env"), "none"):
        try:
            environment = project.yaml.load(record["env"])
        except YAMLError as error:
            raise ValueError("Malformed environment from bst show") from error
        if not isinstance(environment, dict):
            raise ValueError("Invalid environment from bst show")
        value = environment.get("LD_LIBRARY_PATH", "")
        if not isinstance(value, str) or "\x00" in value:
            raise ValueError("LD_LIBRARY_PATH must be a string without NUL")
        # An unset/empty variable adds no directories. Embedded empty entries
        # retain their cwd semantics and are validated by Resolver.expand().
        directories = re.split(r"[:;]", value) if value else []
        paths.append(directories)
    if not paths:
        raise ValueError("No target environment from bst show")
    if any(value != paths[0] for value in paths[1:]):
        raise ValueError("Targets have different LD_LIBRARY_PATH values; inspect them separately")
    return paths[0]


def collect(args, runner, cas=None, *, profile=None):
    try:
        from .archive import inspect
    except ImportError as error:
        raise ValueError("ELF analysis requires pyelftools. Install bst-tools[elf]") from error

    entries = []
    coverage = {"selected": 0, "inspected": 0, "missing": [], "skipped": [], "errors": [], "complete": False}
    if args.archive and (args.targets or args.directory or args.option):
        raise ValueError("--archive cannot be combined with live project arguments")
    if not args.archive and not args.targets:
        raise ValueError("Specify live targets or --archive OWNER TAR")
    archives = artifacts.archive_inputs(args.archive)

    def execute(argv):
        result = runner(argv, timeout=args.timeout, limit=32 * 1024 * 1024)
        if result.returncode or result.timed_out or result.truncated:
            raise ValueError(result.stderr.strip() or "BuildStream command failed, timed out or exceeded output limit")
        return result.stdout

    project = None
    graph = None
    if archives:
        keys = dict.fromkeys(archives)
        coverage["selected"] = len(keys)
    else:
        project = Project(args.directory, args.option, run=execute)
        graph = project.graph(args.targets, args.deps)
        if profile is not None:
            profile["library_path"] += project_library_path(project, args.targets)
        keys, missing, skipped = artifacts.select(graph)
        coverage.update(selected=len(graph.selected), skipped=skipped,
                        missing=[{"owner": name, "state": state} for name, state in missing])

    coverage["may_fetch"] = not archives and cas is None
    for result in artifacts.read_many(
        keys, project=project, index=cas, archives=archives or None, export=coverage["may_fetch"],
        runner=runner, timeout=args.timeout, cancelled=getattr(runner, "cancelled", None),
    ):
        owner = result.name
        if result.error is not None:
            coverage["errors"].append({"owner": owner, "message": result.error})
            continue
        records, errors = inspect(result.artifact, max_elf_size=args.max_elf_size)
        if graph:
            provider = result.artifact.provider
            for record in records:
                record.update(artifact_key=provider.key, artifact_digest=provider.tree,
                              dependency_paths=graph.paths(owner))
        entries.extend(records)
        coverage["errors"].extend(errors)
        coverage["inspected"] += 1
    coverage["complete"] = not coverage["missing"] and not coverage["errors"]
    return entries, coverage


def safe(value):
    return "".join(c if c.isprintable() else "\\x%02x" % ord(c) for c in str(value))


def render(report):
    lines = [
        f"ELF files: {len(report['files'])}; findings: {len(report['findings'])}; coverage: {'complete' if report['coverage']['complete'] else 'INCOMPLETE'}"
    ]
    files = {f["id"]: f for f in report["files"]}
    shown = set()
    for context in report["contexts"]:
        entry = files[context["file"]]
        key = (entry["id"], tuple(context["inherited_rpath"]))
        if key in shown:
            continue
        shown.add(key)
        elf = entry["elf"]
        lines += [
            "",
            safe(entry["id"]) + f" [{elf['machine']}, ELF{elf['class']}, {elf['type']}]",
            "  SONAME: " + safe(elf["soname"] or "-"),
            "  RPATH: " + safe(elf["rpath"]),
            "  RUNPATH: " + safe(elf["runpath"]),
        ]
        for dependency in context["dependencies"]:
            label = "  " + safe(dependency["kind"]) + " " + safe(dependency["needed"]) + ": " + dependency["status"]
            if dependency["candidates"]:
                label += " -> " + ", ".join(safe(c["id"]) for c in dependency["candidates"])
            lines.append(label)
            if dependency["status"] != "resolved":
                lines.append("    searched: " + safe(", ".join(dependency["searched"])))
    for finding in report["findings"]:
        if finding.get("reason") == "unexpected-machine":
            lines.append("Unexpected architecture: " + safe(finding["file"]))
    for error in report["coverage"]["errors"]:
        lines.append("Error: " + safe(error))
    for missing in report["coverage"]["missing"]:
        lines.append("Not inspected: " + safe(missing))
    lines.append(
        "Resolution is an explicit target-root model; runtime dlopen, symbol binding, loader caches, hwcaps and integration effects are not modeled."
    )
    return "\n".join(lines)


def main(argv=None):
    args = parser().parse_intermixed_args(argv)
    runner = CommandRunner()
    try:
        profile = load_profile(args.profile, args.library_path)
        with artifacts.cas_context(args, offline=bool(args.archive)) as cas:
            entries, coverage = collect(args, runner, cas, profile=profile)
            if cas is not None:
                coverage["cas_index"] = cas.stats()
        try:
            contexts, findings, errors = Resolver(entries, profile).audit(
                [path_name(p) for p in args.path], args.expect_machine, args.max_contexts
            )
        except ValueError as error:
            contexts, findings, errors = [], [], [{"message": str(error)}]
        coverage["errors"].extend(errors)
        coverage["complete"] &= not errors
        report = {
            "format_version": 1,
            "query": "elf-dependencies",
            "profile": profile,
            "files": sorted([e for e in entries if "elf" in e], key=lambda e: e["id"]),
            "contexts": contexts,
            "findings": findings,
            "coverage": coverage,
            "limitations": [
                "Declared DT_NEEDED/interpreter analysis only; no target code executed.",
                "No host library lookup, ld.so.cache, hwcaps, LD_PRELOAD, secure-execution simulation, dlopen or symbol binding.",
                "Artifact overlaps remain ambiguous; no staging winner or post-integration filesystem is inferred.",
            ],
        }
        print(
            json.dumps(report, ensure_ascii=True, indent=2, sort_keys=True)
            if args.format == "json"
            else render(report)
        )
        return 2 if not coverage["complete"] else 1 if not report["files"] or (args.check and findings) else 0
    except KeyboardInterrupt:
        if args.format == "json":
            print(json.dumps({"format_version": 1, "error": "Interrupted", "complete": False}))
        else:
            print("bst-elf: interrupted", file=sys.stderr)
        return 130
    except (OSError, ValueError, tarfile.TarError) as error:
        if args.format == "json":
            print(json.dumps({"format_version": 1, "error": str(error), "complete": False}))
        else:
            print("bst-elf: " + safe(error), file=sys.stderr)
        return 2
    finally:
        runner.cancel()


if __name__ == "__main__":
    sys.exit(main())

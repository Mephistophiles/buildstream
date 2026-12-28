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
"""Plan offline follow-ups while each inventory is in memory."""

from reprlib import repr as brief
import shlex
import sys

from . import hints


def _query(args, index):
    # Only reconstruct queries from explicit local inputs. Never turn a path
    # found inside a map, an ELF or a saved report into a host filename.
    if args.report:
        name, path = args.report[index]
        return ["bst-sbom", "--report", name, hints.filename(path)]
    if args.profile or args.library_path or args.elf_owner or args.trace or (args.elf and args.elf[index] == "-"):
        return []
    command = ["bst-sbom", "--image", hints.filename(args.image[index])]
    if args.elf:
        command.extend(["--elf", hints.filename(args.elf[index])])
    if args.analyze_elf:
        command.append("--analyze-elf")
        command.extend("--elf-root=" + root for root in args.elf_root or ())
        for flag, value in (("--max-contexts", args.max_contexts), ("--max-elf-size", args.max_elf_size)):
            if value is not None:
                command.extend([flag, str(value)])
    for flag in ("link", "archive", "transform", "lto", "script"):
        for binding in getattr(args, flag):
            command.extend(["--" + flag, *binding])
    return command


def _advice(args, index, report):
    coverage = report["coverage"]
    command = _query(args, index)
    if coverage["elf"] is None and coverage["unaudited"]:
        if args.report or not command:
            yield ("ELF analysis absent. Regenerate the inventory from its original tar with --analyze-elf.",)
        else:
            yield ("Resolve ELF dependencies offline with bst-tools[elf]", *command, "--analyze-elf", "--json")
    elif coverage["elf"] is not None and not coverage["elf"]["complete"]:
        yield ("ELF coverage is incomplete. Inspect coverage.elf.errors before comparing providers.",)
    elif coverage["unaudited"]:
        root = coverage["unaudited"][0]
        yield (f"ELF root {brief(root)} was not audited. Include it with --elf-root when analyzing the original tar.",)

    unbound = next((m for m in report["members"] if m["status"] == "unbound"), None)
    if unbound:
        name = unbound["archive"]
        if name.isprintable() and len(name) <= 512:
            yield (
                f"Unbound archive member {brief(unbound['member'])}. Add --archive {shlex.quote(name)} FILE "
                "to the original --link command using the exact local archive.",
            )
        else:
            yield ("An archive member is unbound. Check --archive MAP_PATH FILE on the original --link command.",)
    if coverage.get("ambiguous_outputs"):
        yield ("Multiple transformations lead to the same bytes. Treat possible paths as alternatives.",)

    missing = next(
        (
            r
            for r in report["requirements"]
            if r["status"] != "resolved"
            and (args.needed is None or args.needed == r["needed"])
            and (args.file is None or args.file in (r["root"], r["consumer"]))
        ),
        None,
    )
    if missing:
        yield (
            f"Root {brief(missing['root'])} needs {brief(missing['needed'])} via {brief(missing['consumer'])} "
            f"({missing['status']}). Check the target library paths.",
        )
    if not command:
        yield ("Save the native inventory with --json, then use --report NAME FILE with --file or --needed.",)
    elif missing and args.needed != missing["needed"]:
        yield ("Inspect this requirement across roots", *command, "--needed=" + missing["needed"])
    elif missing and args.file != missing["root"]:
        yield ("Inspect the affected root", *command, "--file=" + missing["root"])
    elif not args.file and not args.provider and not args.needed:
        member = next((m for m in report["members"] if m["status"] == "matched"), None)
        if member:
            yield ("Find consumers of the matched archive", *command, "--provider", member["archive_sha256"])
        elif report["files"]:
            item = next((f for f in report["files"] if f.get("elf")), report["files"][0])
            yield ("Explain a shipped file", *command, "--file=" + item["path"])


def collect(args, reports, notes):
    """Keep only bounded suggestions, including for search results that omit the source rows."""
    for index, (name, report) in enumerate(reports):
        if index < 3:
            advice = list(_advice(args, index, report))
            if advice:
                notes.append((name, advice))
        yield name, report


def show(notes):
    for name, advice in notes:
        print(f"Next steps for {brief(name)}", file=sys.stderr)
        for purpose, *command in advice:
            if command:
                hints.suggest(purpose, *command)
            else:
                print("  " + purpose, file=sys.stderr)

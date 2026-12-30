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
"""Collect and merge timings for bst-build-history."""

import json
import sys
from pathlib import Path

from bst_tools.core import cli
from bst_tools.core.json_input import read_json

from .build_history import validate
from .build_log import events
from .cli_common import command
from .context import build_context, key_evidence, require_context
from .model import read_snapshot, write_json


def measurements(lines, graph=None):
    for event in events(lines):
        if event["action"] == "build" and event["status"] == "SUCCESS":
            if graph is not None:
                node = graph.nodes.get(event["element"])
                evidence = key_evidence(node.get("key") if node else None, event["key"])
                if evidence not in ("prefix", "full"):
                    raise ValueError(f"{event['element']}: {evidence} key evidence for history snapshot")
            yield {field: event[field] for field in ("element", "seconds", "resolution_seconds")}


def configure(parser):
    parser.description = "Collect successful build durations from BuildStream --log-file logs."
    parser.add_argument("logs", nargs="+", metavar="LOG", help="Main log in default format (- reads stdin)")
    parser.add_argument("--snapshot", metavar="FILE", help="Bind log timings to a strict snapshot (history v2)")
    parser.add_argument("--merge", metavar="FILE", help="Include an existing history, using only new logs as inputs")
    cli.output_options(parser, ("json",), default="json")
    parser.add_argument("-o", "--output", default="-", metavar="FILE", help="Replace atomically (default: stdout)")


def run(args):
    if args.logs.count("-") > 1:
        raise ValueError("Only one log may be read from stdin")
    if args.snapshot == "-" and "-" in args.logs:
        raise ValueError("Only one input may use stdin")
    if args.snapshot and args.output != "-" and Path(args.snapshot).resolve() == Path(args.output).resolve():
        raise ValueError("Output must differ from the history snapshot")
    graph = read_snapshot(args.snapshot, level="graph") if args.snapshot else None
    data = {"format_version": 2 if graph else 1, "measurements": []}
    if graph:
        data["context"] = build_context(graph.metadata)
        require_context(data["context"], data["context"])
    rows = data["measurements"]
    if args.merge:
        previous = read_json(args.merge)
        validate(previous)
        if previous["format_version"] != data["format_version"]:
            raise ValueError("Cannot merge scoped and unscoped history")
        if graph:
            require_context(previous["context"], data["context"], exact_plugins=True)
        rows.extend(previous["measurements"])
    for path in args.logs:
        if path == "-":
            new = list(measurements(sys.stdin, graph))
        else:
            if args.output != "-" and Path(path).resolve() == Path(args.output).resolve():
                raise ValueError("Output must differ from the input log")
            with open(path, encoding="utf-8") as stream:
                new = list(measurements(stream, graph))
        if not new:
            print(f"bst-build-history: {path}: no successful build jobs recognized", file=sys.stderr)
        rows.extend(new)
    validate(data)
    if args.output == "-":
        print(json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2))
    else:
        write_json(data, args.output)
    return 0


def main(argv=None):
    return command("bst-build-history", configure, run, argv)

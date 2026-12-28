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
"""Offline review entry point and explicit artifact bindings. No UI imports at startup."""

import json
from pathlib import Path

from .build_history import read_history
from .build_log import read_log
from .cli_common import command
from .diff_cli import require_terminal, snapshots
from .plan import planning_arguments
from .semantic import SCOPES


def configure(parser):
    parser.description = "Review target dependencies, inputs, keys and optional artifact comparisons together."
    parser.add_argument("old", metavar="BEFORE")
    parser.add_argument("new", metavar="AFTER")
    parser.add_argument(
        "--target", action="append", help="Inspect this exact root (repeatable, first opens initially)"
    )
    planning_arguments(parser.add_argument_group("Build plans (p)"))
    parser.add_argument("--scope", choices=SCOPES, default="all", help="Initial root-relative scope")
    parser.add_argument("--all", action="store_true", help="Include unchanged elements in scope")
    parser.add_argument("--history", action="store_true", help="Start with captured YAML history expanded")
    parser.add_argument("--group-by", choices=("element", "cause"), default="element")
    parser.add_argument(
        "--artifact-report",
        metavar=("ELEMENT", "REPORT.json"),
        nargs=2,
        action="append",
        default=[],
        help="Attach a saved bst-diff JSON report to one exact element (repeatable)",
    )
    parser.add_argument(
        "--archives",
        metavar=("ELEMENT", "BEFORE.tar", "AFTER.tar"),
        nargs=3,
        action="append",
        default=[],
        help="Compare local artifacts on demand (repeatable)",
    )


def read_report(path):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if (
        not isinstance(data, dict)
        or type(data.get("format_version")) is not int
        or data["format_version"] != 1
        or data.get("comparison") != "artifacts"
        or not isinstance(data.get("changes"), list)
    ):
        raise ValueError(f"Expected a bst-diff v1 artifact report in {path}")
    seen = set()
    for item in data["changes"]:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("path"), str)
            or not item["path"]
            or item["path"] in seen
            or item.get("change") not in ("added", "removed", "modified", "unchanged")
            or not all(k in item and (item[k] is None or isinstance(item[k], dict)) for k in ("old", "new"))
        ):
            raise ValueError(f"Invalid or duplicate file change in {path}")
        seen.add(item["path"])
    previews = data.get("text_diffs", {})
    analyses = data.get("analyses", [])
    if (
        not isinstance(previews, dict)
        or not all(isinstance(v, str) for v in previews.values())
        or not isinstance(analyses, list)
        or not all(isinstance(a, dict) for a in analyses)
    ):
        raise ValueError(f"Invalid artifact analyses or text diffs in {path}")
    return data


def attachments(args, names):
    result = {}
    for name, *paths in args.artifact_report + args.archives:
        if name not in names or name in result:
            raise ValueError(f"Unknown or duplicate artifact element: {name}")
        if len(paths) == 1:
            result[name] = read_report(paths[0])
        else:
            if any(not Path(p).is_file() for p in paths):
                raise ValueError(f"Expected two local archive files for {name}")
            result[name] = tuple(paths)
    return result


def run(args):
    require_terminal(args)
    old, new = snapshots(args)
    targets = list(dict.fromkeys(args.target or sorted(set(old.targets) | set(new.targets))))
    missing = set(targets) - (old.nodes.keys() | new.nodes.keys())
    if missing:
        raise ValueError("Unknown review targets: " + ", ".join(sorted(missing)))
    artifacts = attachments(args, old.nodes.keys() | new.nodes.keys())
    if args.jobs and not args.build_history:
        raise ValueError("--jobs requires --build-history")
    if args.actual == "-":
        raise ValueError("Interactive review needs stdin for the terminal. Supply a log file.")
    if args.actual and not args.cold and new.cache_state is None:
        raise ValueError("--actual requires --cache-state in the second snapshot or --cold")
    if args.actual and args.target and new.nodes.keys().isdisjoint(targets):
        raise ValueError("--actual requires a target present in the second snapshot")
    planning = {
        "deps": args.deps or "run",
        "cold": args.cold,
        "retry_failed": args.retry_failed,
        "jobs": args.jobs,
        "history": read_history(args.build_history) if args.build_history else None,
    }
    from .review_tui import ReviewApp

    return (
        ReviewApp(
            old,
            new,
            targets=targets,
            plan_targets=args.target,
            planning=planning,
            build_log=read_log(args.actual) if args.actual else None,
            scope=args.scope or "all",
            artifacts=artifacts,
            labels=(Path(args.old).name, Path(args.new).name),
            show_all=args.all,
            history=args.history,
            grouped=args.group_by == "cause",
        ).run()
        or 0
    )


def main(argv=None):
    return command("bst-review", configure, run, argv)

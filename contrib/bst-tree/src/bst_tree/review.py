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

from bst_tools_core.cli import positive_int

from .build_history import check_history, read_history
from .build_log import read_log
from .cache_audit import audit
from .cli_common import command
from .diff_cli import require_terminal, snapshots
from .model import read_snapshot, snapshot_window
from .plan import planning_arguments
from .semantic import SCOPES


def configure(parser):
    parser.description = "Review two snapshots or explore cache history with repeated --run SNAPSHOT LOG pairs."
    parser.add_argument("old", metavar="BEFORE", nargs="?")
    parser.add_argument("new", metavar="AFTER", nargs="?")
    parser.add_argument(
        "--run",
        dest="runs",
        action="append",
        nargs=2,
        metavar=("SNAPSHOT", "LOG"),
        help="Review cache activity across strict pre-build snapshots and logs, oldest first (repeatable)",
    )
    parser.add_argument("--days", type=positive_int, help="Look back N days from the last dated --run snapshot")
    parser.add_argument("--target", action="append", help="Inspect this exact root (repeatable, first opens initially)")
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


class ReviewSeries:
    """Retain the audit, loading only the comparison selected in the UI."""

    def __init__(self, pairs, days, deps):
        if any("-" in pair for pair in pairs):
            raise ValueError("Interactive review needs snapshot and log files, not stdin")
        paths, _ = snapshot_window([p for p, _ in pairs], days)
        self.files = {str(p): self.stamp(p) for pair in pairs[-len(paths) :] for p in pair}
        self.report = audit(pairs, days=days, deps=deps, limit=None)
        self.runs = self.report["runs"]
        self.check(self.files)
        self.totals = {(r["element"], r["key"]): r for r in self.report["ranking"]}
        self.jobs = [(i, j) for i, run in enumerate(self.runs, 1) for j in run["jobs"]]
        self.jobs.sort(key=lambda pair: ("repeat" not in pair[1], -pair[1]["seconds"], pair[1]["element"], pair[0]))
        self.selection = ("all" if self.jobs else "runs", "", 0, False)

    @staticmethod
    def stamp(path):
        info = Path(path).stat()
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns

    def check(self, paths):
        for path in paths:
            if self.stamp(path) != self.files[path]:
                raise ValueError(f"File changed since audit. Restart bst-review to reload {path}")

    def load(self, before, after):
        # Run numbers are one-based, as in bst-cache-audit JSON.
        first, last = self.runs[before - 1], self.runs[after - 1]
        paths = first["snapshot"], last["snapshot"], last["log"]
        self.check((*paths, first["log"]))
        old = read_snapshot(paths[0])
        new = read_snapshot(paths[1]) if paths[1] != paths[0] else old
        log = read_log(paths[2])
        self.check((*paths, first["log"]))
        labels = (f"#{before} {Path(paths[0]).name}", f"#{after} {Path(paths[1]).name}")
        return old, new, log, labels


def run(args):
    require_terminal(args)
    if args.runs:
        if args.old or args.new or args.actual or args.archives or args.artifact_report:
            raise ValueError("--run supplies its own comparison and logs. Attach artifacts in two-snapshot mode.")
    elif not args.old or not args.new or args.days:
        raise ValueError("Supply BEFORE AFTER or --run SNAPSHOT LOG pairs. --days requires --run.")
    if args.jobs and not args.build_history:
        raise ValueError("--jobs requires --build-history")
    series = None
    if args.runs:
        series = ReviewSeries(args.runs, args.days, args.deps or "run")
        end = len(series.runs)
        old, new, log, labels = series.load(max(1, end - 1), end)
    else:
        old, new = snapshots(args)
        log = None
        labels = Path(args.old).name, Path(args.new).name
    targets = list(dict.fromkeys(args.target or sorted(set(old.targets) | set(new.targets))))
    missing = set(targets) - (old.nodes.keys() | new.nodes.keys())
    if missing:
        raise ValueError("Unknown review targets: " + ", ".join(sorted(missing)))
    artifacts = attachments(args, old.nodes.keys() | new.nodes.keys())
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
    if planning["history"]:
        check_history(planning["history"], (old, new))
    from .review_tui import ReviewApp

    return (
        ReviewApp(
            old,
            new,
            targets=targets,
            plan_targets=args.target,
            planning=planning,
            build_log=read_log(args.actual) if args.actual else log,
            series=series,
            scope=args.scope or "all",
            artifacts=artifacts,
            labels=labels,
            show_all=args.all,
            history=args.history,
            grouped=args.group_by == "cause",
        ).run()
        or 0
    )


def main(argv=None):
    return command("bst-review", configure, run, argv)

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
"""CLI and text output for the offline cache audit."""

import json

from bst_tools.core import cli
from bst_tools.core.cli import positive_int

from .cache_analysis import audit
from .cache_pressure import Pressure, pressure_lines
from .cli_common import command
from .context import describe_context


def render(report):
    s = report["summary"]
    rate = s["local_availability"]
    lines = [
        f"Cache audit · {s['runs']} runs · {s['incomplete_sessions']} incomplete",
        describe_context(report["compatibility"]),
        f"Local availability before build   {s['planned_cached']}/{s['planned_cached'] + s['planned_build']}   "
        + (f"{rate:.1%}" if rate is not None else "unknown")
        + f"   ({s['cache_snapshots']} snapshots with states)",
        f"Successful builds   {s['builds']} · {s['build_seconds']:g}s   Pulls   {s['pulls']} · {s['pull_seconds']:g}s",
        (
            f"Builds by snapshot key   {s['builds_changed']} changed · {s['builds_unchanged']} unchanged · "
            f"{s['builds_first_seen']} first seen · {s['builds_unresolved']} unresolved"
        ),
        f"Builds after pull attempts   {s['builds_after_skipped_pull']} skipped · {s['builds_after_failed_pull']} failed",
        f"Repeated builds   {s['repeats']} · {s['repeat_seconds']:g}s",
        f"  Full log keys   {s['full_repeats']} · {s['full_repeat_seconds']:g}s",
        f"  Snapshot and prefix   {s['prefix_repeats']} · {s['prefix_repeat_seconds']:g}s",
        f"Excluded jobs   {s['missing']} missing keys · {s['mismatch']} mismatches · {s['ambiguous']} ambiguous",
        f"Previously cached, now pending with the same key   {s['no_longer_cached']}",
        f"Built despite cached state   {s['built_despite_cached']}   First build after a pull   {s['built_after_pull']}",
    ]
    if "pressure" in report:
        lines.extend(pressure_lines(report))
    if report["ranking"]:
        lines.append("\nRepeated work by element and key")
    for row in report["ranking"]:
        lines.append(
            f"  {row['seconds']:g}s   {row['count']} repeats ({row['full_count']} full)   {row['element']}   {row['key']}"
        )
    if report["explain"]:
        lines.append("\n" + report["explain"])
        for i, run in enumerate(report["runs"], 1):
            detail = run["explanation"]
            lines.append(
                f"  #{i} {run['snapshot']}   {detail['transition']}   {detail['state'] or 'unknown state'}   {detail['key'] or '?'}"
            )
            if detail.get("prediction") or detail.get("outcome"):
                lines.append(
                    f"    Plan   {detail.get('prediction') or 'unknown'}   Log   {detail.get('outcome') or 'no job'}"
                )
            for key in ("local", "added_inputs", "removed_inputs", "changed_inputs"):
                if detail.get(key):
                    lines.append(f"    {key}   " + ", ".join(detail[key]))
            for event in detail["events"]:
                seconds = event["seconds"]
                value = "" if seconds is None else f" {seconds:g}s"
                lines.append(f"    {event['action']} {event['status']}{value}   {event['key'] or '?'}")
            for job in run["jobs"]:
                if job["element"] == report["explain"]:
                    extra = f"   repeated from run #{job['prior_build_run']}" if "repeat" in job else ""
                    lines.append(f"    {job['action']} key evidence   {job['evidence']}{extra}")
    if report["issues"]:
        lines.append("\nCheck findings   " + ", ".join(report["issues"]))
    lines.append(
        "Repeated time sums successful jobs. Parallel execution and cache availability affect possible savings."
    )
    return "\n".join(lines)


def configure(parser):
    parser.description = (
        "Audit cache availability and repeated build jobs across ordered pre-build snapshots and logs."
    )
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument(
        "--pressure", metavar="MANIFEST", help="Relate ordered CAS observations to explicitly bound jobs offline"
    )
    inputs.add_argument(
        "--run",
        dest="runs",
        nargs=2,
        action="append",
        metavar=("SNAPSHOT", "LOG"),
        help="One strict snapshot and its main log, oldest first (repeatable, - reads one log from stdin)",
    )
    cli.dependency_option(parser, "run", help="Same selection used by bst build")
    parser.add_argument(
        "--days", type=positive_int, help="Look back N days from the last YYYY-MM-DD-prefixed snapshot"
    )
    parser.add_argument("--explain", metavar="ELEMENT", help="Show key changes, local inputs and scheduler events")
    parser.add_argument("--pattern", help="Filter the pressure ranking by project/element glob")
    size = parser.add_mutually_exclusive_group()
    size.add_argument("--top", type=positive_int, default=10, help="Limit each ranking (default: 10)")
    size.add_argument("--all", action="store_true", help="Show all repeated keys and matching pressure packages")
    cli.output_options(parser)
    cli.check_argument(parser, "repeats, conflicting cache evidence or incomplete results")


def run(args):
    if args.pattern is not None and not args.pressure:
        raise ValueError("--pattern requires --pressure")
    limit = None if args.all else args.top
    pressure = Pressure(args.pressure, pattern=args.pattern or "*", top=limit) if args.pressure else None
    result = audit(
        pressure.pairs if pressure else args.runs,
        days=args.days,
        deps=args.deps,
        explain=args.explain,
        limit=limit,
        pressure=pressure,
    )
    print(
        json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) if args.format == "json" else render(result)
    )
    return cli.check_status(args, lambda: result["issues"])


def main(argv=None):
    return command("bst-cache-audit", configure, run, argv)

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
"""Standalone bst-impact entry point."""

import json

from bst_tools.core import cli

from . import usage_options, usage_review
from .adapter import capture
from .cli_common import command, project_arguments
from .impact import compare_impact, consumers, has_impact, removal_impact
from .model import read_snapshot
from .traversal import SCOPES


def configure_parser(parser):
    parser.description = "Inspect consumers, simulate dependency removals or compare two graph snapshots."
    parser.usage = (
        "%(prog)s ELEMENT [TARGET ...] [--snapshot FILE] [options]\n"
        "       %(prog)s [TARGET ...] [--snapshot FILE] --remove ELEMENT [options]\n"
        "       %(prog)s [TARGET ...] [--snapshot FILE] --remove-edge FROM TO [options]\n"
        "       %(prog)s --snapshot FILE --suggest-build CONSUMER --trace JSONL [options]\n"
        "       %(prog)s --compare BEFORE AFTER [options]"
    )
    parser.add_argument("names", nargs="*", help="Element followed by targets, or just targets for simulation")
    inputs = parser.add_mutually_exclusive_group()
    inputs.add_argument("--snapshot", metavar="FILE", help="Read a graph offline (- for stdin)")
    inputs.add_argument("--compare", nargs=2, metavar=("BEFORE", "AFTER"), help="Compare real snapshots")
    parser.add_argument("--target", action="append", default=[], help="Select a root, including a nested element")
    parser.add_argument("--scope", choices=SCOPES, default="all", help="Default: full graph plus build and run views")
    parser.add_argument(
        "--remove", action="append", default=[], metavar="ELEMENT", help="Drop a node and all its edges"
    )
    parser.add_argument(
        "--remove-edge",
        action="append",
        default=[],
        nargs=2,
        metavar=("FROM", "TO"),
        help="Drop one consumer-to-dependency edge, including both roles",
    )
    parser.add_argument(
        "--remove-role",
        action="append",
        default=[],
        nargs=3,
        metavar=("FROM", "TO", "ROLE"),
        help="Drop only build or run from an edge",
    )
    cli.check_argument(parser, "affected roots, membership or observed key changes")
    parser.add_argument(
        "--build-history", metavar="FILE", help="Estimate changed key work or avoided cold work in trace review"
    )
    parser.add_argument("--suggest-build", metavar="CONSUMER", help="Simulate unobserved build roles with --trace")
    usage_options.trace_argument(parser)
    project_arguments(parser)


def _load(path):
    return read_snapshot(path, level="graph")


def analyze(args):
    limits = usage_options.review_limits(args)
    editing = bool(args.remove or args.remove_edge or args.remove_role)
    pair = args.compare
    if (
        not editing
        and not args.snapshot
        and not pair
        and len(args.names) == 2
        and all(n.endswith((".json", ".json.gz", ".bstsnap")) or n == "-" for n in args.names)
    ):
        pair = args.names
    if (args.snapshot or pair) and (args.directory or args.option):
        raise ValueError("Offline inputs cannot be combined with -C or project options")
    if args.trace or args.suggest_build is not None:
        if not args.trace:
            raise ValueError("--suggest-build requires --trace")
        usage_options.validate_trace_options(args)
        from .build_history import read_history

        return usage_review.impact_report(
            _load(args.snapshot),
            args.suggest_build,
            usage_options.streams(args.trace),
            targets=args.names + args.target,
            scope=args.scope,
            history=read_history(args.build_history) if args.build_history else None,
            **limits,
        )
    if pair:
        if editing or (args.compare and args.names):
            raise ValueError("Use --target with --compare and omit simulated edits and positional elements")
        if pair == ["-", "-"]:
            raise ValueError("Only one snapshot may be read from stdin")
        old, new = map(_load, pair)
        report = compare_impact(old, new, targets=args.target or None, scope=args.scope)
        if args.build_history:
            from .build_history import estimate, read_history

            changed = {key["name"] for row in report["targets"] for key in row["observed_keys"]["changed"]}
            report["estimate"] = estimate(sorted(changed), read_history(args.build_history), graphs=(old, new))
        return report

    if args.build_history:
        raise ValueError("--build-history requires two snapshots to compare")

    if not editing and not args.names:
        raise ValueError("Supply an element, a removal or --compare")
    roots = (args.names if editing else args.names[1:]) + args.target
    if args.snapshot:
        graph = _load(args.snapshot)
        targets = roots or None
    else:
        if not roots:
            raise ValueError("Live analysis requires at least one target or --snapshot FILE")
        graph = capture(
            sorted(set(roots)), args.directory, args.option, timeout=args.timeout, output_limit=args.output_limit
        )
        targets = graph.targets  # bst resolves links to canonical element names.
    if editing:
        return removal_impact(
            graph,
            targets=targets,
            scope=args.scope,
            remove=args.remove,
            remove_edges=args.remove_edge,
            remove_roles=args.remove_role,
        )
    return consumers(graph, args.names[0], targets=targets, scope=args.scope)


def render(report):
    mode = report["mode"]
    if mode == "consumers":
        lines = [f"Consumers of {report['element']}   |   {len(report['affected_targets'])} affected target(s)"]
    elif mode == "simulate":
        lines = ["Simulated removal"]
        edits = report["removals"]
        lines.extend(f"  - {n}" for n in edits["elements"])
        deleted = set(edits["elements"])
        for edge in edits["edges"]:
            if edge["from"] not in deleted and edge["to"] not in deleted:
                lines.append(f"  - {edge['from']} -> {edge['to']} [{'/'.join(edge['roles'])}]")
    else:
        lines = ["Snapshot comparison"]
        lines.extend(f"  + target {n}" for n in report["targets_added"])
        lines.extend(f"  - target {n}" for n in report["targets_removed"])
        if not report["targets"]:
            lines.append("No common targets to compare.")
    if "usage" in report:
        lines.extend(usage_options.render(report["usage"]))
    for row in report["targets"]:
        lines.append("\n" + row["target"])
        for scope, view in row["scopes"].items():
            label = "Full graph" if scope == "all" else "@" + scope
            if mode == "consumers":
                if not view["path"]:
                    lines.append(f"  {label}   unreachable")
                    continue
                lines.append(f"  {label}   {len(view['direct'])} direct, {len(view['transitive'])} indirect")
                lines.append("    Path     " + " -> ".join(view["path"]))
                for field, title in (("direct", "Direct"), ("transitive", "Indirect")):
                    if view[field]:
                        lines.append(f"    {title:<8} " + ", ".join(view[field]))
            else:
                lines.append(
                    f"  {label}   {view['before']} -> {view['after']}   +{len(view['added'])} -{len(view['removed'])}"
                )
                lines.extend(f"    - {n}" for n in view["removed"])
                lines.extend(f"    + {n}" for n in view["added"])
                if view["retained"]:
                    lines.append("    Still reachable")
                    lines.extend("      = " + " -> ".join(item["path"]) for item in view["retained"])
        if mode == "compare":
            keys = row["observed_keys"]
            lines.append(f"  Observed keys   {len(keys['changed'])} changed, {len(keys['unknown'])} unknown")
            lines.extend(f"    ~ {k['name']}  {k['old']} -> {k['new']}" for k in keys["changed"])
    if "estimate" in report:
        from .plan_render import render_estimate

        label = "Avoided cold work across targets" if "usage" in report else "Observed key changes across targets"
        lines.extend(["\n" + label, render_estimate(report["estimate"])])
    if "usage" in report:
        lines.append("\nSimulation only. Cache availability and edited builds were not checked.")
    else:
        lines.append("\nGraph analysis only. Cache availability and actual builds were not checked.")
    return "\n".join(lines)


def run(args):
    report = analyze(args)
    print(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) if args.format == "json" else render(report)
    )
    return cli.check_status(args, lambda: has_impact(report))


def main(argv=None):
    return command("bst-impact", configure_parser, run, argv, intermixed=True)

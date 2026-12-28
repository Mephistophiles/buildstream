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
"""Standalone snapshot comparisons and cache key explanations."""

import json
import os
import sys

from bst_tools.core.cli import require_tui

from .cli_common import command
from .diff import DIFF_FIELDS, compare, has_changes, render_flat, render_tree
from .model import read_snapshot


def comparison_arguments(parser, formats):
    parser.add_argument("old", help="Baseline snapshot (use - for stdin)")
    parser.add_argument("new", help="Updated snapshot (use - for stdin)")
    parser.add_argument("--format", choices=formats, help=f"Output format (default: {formats[0]})")
    parser.add_argument(
        "--tui", dest="format", action="store_const", const="tui", help="Open the interactive change inspector"
    )
    parser.add_argument("--check", action="store_true", help="Exit 1 if the comparison has changes")


def field_arguments(parser):
    fields = parser.add_mutually_exclusive_group()
    fields.add_argument(
        "--fields", nargs="+", choices=DIFF_FIELDS, help="Compare only these fields plus graph structure"
    )
    fields.add_argument("--ignore-fields", nargs="+", choices=DIFF_FIELDS, help="Ignore these fields")
    fields.add_argument("--structure-only", action="store_true", help="Compare only nodes, typed edges and targets")


def semantic_arguments(parser):
    parser.add_argument(
        "--scope", choices=("all", "run", "build"), default="all", help="Dependency roles to compare (default: all)"
    )
    parser.add_argument(
        "--target", action="append", metavar="TARGET", help="Compare from an element present in both snapshots; repeatable (default: common snapshot roots)"
    )


def color_argument(parser):
    parser.add_argument(
        "--color",
        choices=("auto", "always", "never"),
        default="auto",
        help="Color text output (default: auto; respects NO_COLOR)",
    )


def explanation_arguments(parser):
    parser.add_argument("--explain", action="store_true", help="Include observed inputs and dependency candidates")
    parser.add_argument("--history", action="store_true", help="Expand saved histories in the explanation")


def configure_graph(parser):
    parser.description = "Compare element fields, typed dependency edges and targets in two snapshots."
    comparison_arguments(parser, ("flat", "tree", "json", "tui"))
    field_arguments(parser)
    explanation_arguments(parser)
    color_argument(parser)
    parser.add_argument("--all", action="store_true", help="Include unchanged elements in text output")
    parser.add_argument("--reverse", action="store_true", help="Render the tree from dependencies to consumers")


def configure_closure(parser):
    parser.description = "Compare reachable dependencies and their build/runtime roles for each common target."
    comparison_arguments(parser, ("text", "json", "tui"))
    semantic_arguments(parser)
    field_arguments(parser)
    explanation_arguments(parser)
    color_argument(parser)
    parser.add_argument("--all", action="store_true", help="Include unchanged dependencies")


def configure_explain(parser):
    parser.description = "Explain observed input changes and dependency candidates for changed element cache keys."
    comparison_arguments(parser, ("text", "json", "tui"))
    field_arguments(parser)
    parser.add_argument("--group-by", choices=("element", "cause"), default="element",
                        help="Group observed inputs and possible downstream effects by cause")
    parser.add_argument("--history", action="store_true", help="Include saved YAML input histories")


def snapshots(args, *, level="full"):
    if args.old == args.new == "-":
        raise ValueError("Only one snapshot may be read from stdin")

    return read_snapshot(args.old, level=level), read_snapshot(args.new, level=level)


def selected_fields(args):
    if args.structure_only:
        return set()
    if args.fields is not None:
        return set(args.fields)
    return set(DIFF_FIELDS) - set(args.ignore_fields or ())


def output_json(report):
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))


def use_color(args):
    return args.color == "always" or (args.color == "auto" and sys.stdout.isatty() and "NO_COLOR" not in os.environ)


def require_terminal(args):
    if not sys.stdin.isatty() or not sys.stdout.isatty() or "-" in (args.old, args.new):
        raise ValueError("interactive diff requires a terminal (TTY) and two snapshot files")
    require_tui("bst-tools")


def open_tui(args, old, new, fields, *, semantic_model=None):
    require_terminal(args)
    from .diff_tui import DiffExplorer

    DiffExplorer(
        old,
        new,
        fields=fields,
        show_all=getattr(args, "all", False),
        labels=(os.path.basename(args.old), os.path.basename(args.new)),
        semantic=semantic_model is not None,
        semantic_scope=getattr(args, "scope", "all"),
        semantic_model=semantic_model,
        history=getattr(args, "history", False),
        grouped=getattr(args, "group_by", None) == "cause",
    ).run()


def explain(args, old, new, fields, *, model=None):
    from .explain import analyze_pair

    return analyze_pair(old, new, model=model, fields=fields, limit=None if args.format == "json" else 10,
                   history=args.history, grouped=getattr(args, "group_by", None) == "cause")


def print_explanation(report):
    from .explain import render_explanation

    if "groups" in report:
        from .causes import render_groups

        print(render_groups(report))
    else:
        print(render_explanation(report))


def run_graph(args):
    if args.history and not (args.explain or args.format == "tui"):
        raise ValueError("--history requires --explain or --format tui")
    args.format = args.format or ("tree" if args.reverse else "flat")
    if args.reverse and args.format in ("flat", "tui"):
        raise ValueError("--reverse applies to tree output; use --format tree")
    fields = selected_fields(args)
    # JSON includes both original snapshot versions. Keep all evidence
    # there and in the combined inspector, even with field filters.
    level = "details" if "details" in fields else "graph"
    if args.explain or args.format in ("tui", "json"):
        level = "full"
    old, new = snapshots(args, level=level)
    delta = compare(old, new, fields=fields)
    if args.format == "tui":
        open_tui(args, old, new, fields)
    elif args.format == "json":
        if args.explain:
            delta["explanation"] = explain(args, old, new, fields)
        output_json(delta)
    else:
        if args.format == "tree":
            print(render_tree(old, new, delta, args.all, use_color(args), reverse=args.reverse))
        else:
            print(render_flat(old, new, delta, args.all, use_color(args)))
        if args.explain:
            print()
            print_explanation(explain(args, old, new, fields))
    return 1 if args.check and has_changes(delta) else 0


def run_closure(args):
    from .semantic import SemanticDiff, has_semantic_changes, render_semantic

    if not args.explain and (args.history or args.fields or args.ignore_fields or args.structure_only):
        raise ValueError("Field selection and --history require --explain for a closure diff")
    dedicated_tui = args.format == "tui" and not args.explain
    if dedicated_tui:
        require_terminal(args)
    old, new = snapshots(args, level="full" if args.explain else "graph")
    model = SemanticDiff(old, new, args.target, with_consumers=args.explain)
    scope = args.scope
    if dedicated_tui:
        from .closure_tui import ClosureDiffApp

        ClosureDiffApp(
            model,
            scope=scope,
            show_all=args.all,
            labels=(os.path.basename(args.old), os.path.basename(args.new)),
        ).run()
        return 1 if args.check and has_semantic_changes(model.report(scope, limit=0, include_edges=False)) else 0

    fields = selected_fields(args)
    as_json = args.format == "json"
    report = model.report(
        scope,
        show_all=args.all,
        limit=None if as_json else 10,
        include_edges=as_json or (scope == "all" and args.format != "tui"),
    )
    if args.format == "tui":
        open_tui(args, old, new, fields, semantic_model=model)
    elif args.format == "json":
        if args.explain:
            report["explanation"] = explain(args, old, new, fields, model=model)
        output_json(report)
    else:
        print(render_semantic(report, color=use_color(args), target_first=bool(args.target)))
        if args.explain:
            print()
            print_explanation(explain(args, old, new, fields, model=model))
    return 1 if args.check and has_semantic_changes(report) else 0


def run_explain(args):
    old, new = snapshots(args)
    fields = selected_fields(args)
    if args.format == "tui":
        open_tui(args, old, new, fields)
    else:
        report = explain(args, old, new, fields)
        if args.format == "json":
            output_json(report)
        else:
            print_explanation(report)
    return 1 if args.check and has_changes(compare(old, new, fields=fields)) else 0


def graph_main(argv=None):
    return command("bst-graph-diff", configure_graph, run_graph, argv)


def closure_main(argv=None):
    return command("bst-closure-diff", configure_closure, run_closure, argv)


def explain_main(argv=None):
    return command("bst-key-explain", configure_explain, run_explain, argv)

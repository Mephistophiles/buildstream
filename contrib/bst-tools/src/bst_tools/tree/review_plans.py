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
"""Plan comparison for the selected build roots, with links back to snapshot evidence."""

import asyncio
from typing import ClassVar

from rich.text import Text
from textual import on
from textual.binding import Binding
from textual.screen import Screen
from textual.widgets import DataTable, Footer, Input, RichLog, Static

from .build_log import LABELS, compare_log
from .plan import plan
from .result_table import ResultTable, compact_name
from .traversal import walk


def compare_plans(graphs, targets, options, log):
    reports = []
    for graph in graphs:
        roots = [n for n in (targets or graph.targets) if n in graph.nodes]
        if not roots or (graph.cache_state is None and not options.get("cold")):
            reports.append(None)
        else:
            reports.append(plan(graph, roots, **options))
    actual = compare_log(reports[1], log) if log and reports[1] else None
    return reports, actual


def summary(label, report):
    if report is None:
        return label + "   No selected target or no cache states (use --cache-state or --cold)"
    result = f"{label}   {len(report['build'])} build, {len(report['cached'])} cached"
    if not report["complete"]:
        result += f", {len(report['blocked'])} blocked, {len(report['unknown'])} unknown"
    timing = report.get("estimate")
    if timing:
        for key, title in (
            ("serial_seconds", "serial"),
            ("critical_path_seconds", "path"),
            ("scheduled_seconds", "scheduled"),
        ):
            if key in timing:
                seconds = timing[key]
                result += f" · {title} " + ("?" if seconds is None else f"{seconds:g}s")
    return result


class PlanScreen(Screen):
    CSS = """
    #plan-title { height: auto; max-height: 7; padding: 0 1; color: $accent; }
    #plan-list { height: 40%; min-height: 4; }
    #plan-details { height: 1fr; padding: 0 1; }
    """
    BINDINGS: ClassVar = [
        ("escape", "back", "Back"),
        ("slash", "search", "Search"),
        ("x", "differences", "Differences"),
        ("i", "follow('inputs')", "Inputs"),
        Binding("K", "follow('keys')", "Keys", key_display="Shift+K"),
        Binding("enter", "follow('keys')", "Keys", priority=True, show=False),
        Binding("j", "row(1)", "Down", show=False),
        Binding("k", "row(-1)", "Up", show=False),
    ]

    def compose(self):
        yield Static("Computing plans…", id="plan-title", markup=False)
        yield Input(placeholder="Filter element names…", id="plan-search")
        yield ResultTable(id="plan-list", cursor_type="row", zebra_stripes=True)
        yield RichLog(id="plan-details", wrap=True, markup=False, highlight=False, min_width=1, auto_scroll=False)
        yield Footer()

    async def on_mount(self):
        self.names = []
        self.rows = []
        self.differences = False
        table = self.query_one(ResultTable)
        table.add_columns("Before", "After", "Observed", "Element")
        table.focus()
        app = self.app
        if app.plans is None:
            try:
                app.plans = await asyncio.to_thread(
                    compare_plans, (app.old, app.new), app.plan_targets, app.planning, app.build_log
                )
            except ValueError as exc:
                self.query_one("#plan-title", Static).update(str(exc))
                return
        self.reports, actual = app.plans
        self.observed = actual["elements"] if actual else {}
        self.sides = [r["elements"] if r else {} for r in self.reports]
        lines = [
            f"Build plans · all selected roots · deps={app.planning.get('deps', 'run')}"
            + (" · cold" if app.planning.get("cold") else "")
        ]
        lines.extend(summary(label, report) for label, report in zip(("Before", "After"), self.reports))
        if actual:
            elapsed = actual["elapsed_seconds"]
            runtime = "" if elapsed is None else f" · {elapsed:g}s"
            lines.append(
                f"Log ({actual['session']}) · {len(actual['unexpected'])} unexpected · "
                f"{len(actual['pulled'])} pulled · {len(actual['skipped'])} skipped{runtime}"
            )
        self.query_one("#plan-title", Static).update("\n".join(lines))
        names = self.sides[0].keys() | self.sides[1].keys() | self.observed.keys()
        self.names = sorted(names, key=lambda n: (not self.discrepancy(n), not self.changed(n), n))
        self.populate()

    def discrepancy(self, name):
        row = self.observed.get(name)
        return bool(row and (row["outcome"] != "matched" or row["key_mismatch"] or row["build_count"] > 1))

    def changed(self, name):
        return self.sides[0].get(name) != self.sides[1].get(name)

    @on(Input.Changed)
    def populate(self):
        if not hasattr(self, "reports"):
            return
        term = self.query_one(Input).value.casefold()
        self.rows = [
            n
            for n in self.names
            if term in n.casefold() and (not self.differences or self.discrepancy(n) or self.changed(n))
        ]
        self.query_one(ResultTable).set_results(len(self.rows), self.cells)
        self.show_details()

    def cells(self, index):
        name = self.rows[index]
        actions = [
            side.get(name, {}).get("action", "—" if report else "?") for side, report in zip(self.sides, self.reports)
        ]
        row = self.observed.get(name)
        label = "—"
        if row:
            label = "Key mismatch" if row["key_mismatch"] else LABELS[row["outcome"]]
        return *actions, label, compact_name(name, self.app.size.width - 47)

    def selected(self):
        index = self.query_one(ResultTable).result_index
        return self.rows[index] if index < len(self.rows) else None

    @on(DataTable.RowHighlighted)
    def show_details(self):
        log = self.query_one(RichLog)
        log.clear()
        name = self.selected()
        if not name:
            log.write("No differences in this filter." if self.differences else "No matching jobs.")
            return
        log.write(Text(name, style="bold"))
        for label, side, report in zip(("Before", "After"), self.sides, self.reports):
            row = side.get(name)
            if not row:
                log.write(label + ("   Not required" if report else "   No plan"))
                continue
            reason = row["via"] + (" of " + row["required_by"] if row["required_by"] else "")
            timing = report.get("estimate", {}).get("elements", {}).get(name)
            duration = f" · {timing['median_seconds']:g}s median" if timing else ""
            log.write(Text(f"{label}   {row['action']} [{row['state'] or 'unobserved'}] · {reason}{duration}"))
        row = self.observed.get(name)
        if row:
            text = "Observed   " + LABELS[row["outcome"]]
            if row["observed_key"]:
                text += " · " + row["observed_key"]
            if row["key_mismatch"] and row["outcome"] != "key_mismatch":
                text += " · key mismatch"
            for kind in ("build", "pull"):
                if row[kind + "_count"]:
                    text += f" · {row[kind + '_count']} {kind} ({row[kind + '_seconds']:g}s)"
            log.write(Text(text))
        log.scroll_home(animate=False)

    def check_action(self, action, parameters):
        if action in ("row", "follow"):
            return isinstance(self.focused, DataTable)
        return action == "back" or not isinstance(self.focused, Input)

    def action_differences(self):
        self.differences = not self.differences
        self.query_one(Input).placeholder = "Filter differences…" if self.differences else "Filter element names…"
        self.populate()

    def action_row(self, direction):
        table = self.query_one(ResultTable)
        if direction > 0:
            table.action_cursor_down()
        else:
            table.action_cursor_up()

    def action_search(self):
        self.query_one(Input).focus()

    def action_back(self):
        if isinstance(self.focused, Input):
            self.query_one(ResultTable).focus()
        else:
            self.dismiss()

    def action_follow(self, section):
        name = self.selected()
        if not name:
            return
        if name in self.app.in_scope:
            self.dismiss((self.app.target, name, section))
            return
        # Find a root covering this element without walking the graph once per root.
        for adjacency in reversed(self.app.adjacency):
            parents = walk(adjacency, self.app.roots, destination=name)
            state = (name, "all")
            if state in parents:
                while parents[state] is not None:
                    state = parents[state]
                self.dismiss((state[0], name, section))
                return
        self.notify("No path from a selected root in either snapshot.")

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
"""Offline inspection of the same changes and routes printed by bst-sbom."""

from typing import ClassVar

from rich.text import Text
from textual import on
from textual.app import App
from textual.widgets import DataTable, Footer, RichLog, Static

from .release_compare import details, summary
from .release_metadata import by_change
from .result_table import ResultTable, compact_name


class ReleaseApp(App):
    CSS = """
    #state { height: auto; color: $accent; }
    ResultTable { height: 40%; }
    RichLog { height: 1fr; }
    """
    BINDINGS: ClassVar = [
        ("q", "quit", "Quit"),
        ("tab", "focus_next", "Switch pane"),
        ("g", "gaps", "Coverage"),
    ]

    def __init__(self, report):
        super().__init__()
        self.report = report
        self.rows = report["changes"]
        self.metadata = by_change(report)

    def compose(self):
        state = next(summary(self.report)) + "   ·   Manual producer associations"
        if "expectations" in self.report:
            count = sum(len(e["paths"]) for e in self.report["expectations"].values())
            state += f"   ·   {count} required path checks (g)"
        yield Static(state, id="state", markup=False)
        yield ResultTable(cursor_type="row", zebra_stripes=True)
        yield RichLog(wrap=True, auto_scroll=False, min_width=1, highlight=False, markup=False)
        yield Footer()

    def on_mount(self):
        table = self.query_one(ResultTable)
        table.add_columns("Consumer", "Changes", "File")
        if self.metadata:
            table.add_column("Build metadata")
        table.set_results(len(self.rows), self.cells)
        table.focus()
        self.show_details()

    def cells(self, i):
        row = self.rows[i]
        path = (row["after"] or row["before"])["file"]
        cells = (
            compact_name(row["output"], 30),
            Text(", ".join(row["changes"])),
            compact_name(path, 50),
        )
        if self.metadata:
            fields = []
            entries = self.metadata.get(i, ())
            if any("tools" in diff or "missing_tools" in diff for diff, _ in entries):
                fields.append("tools")
            if any("snapshot" in diff for diff, _ in entries):
                fields.append("snapshot")
            cells += (Text(", ".join(fields)),)
        return cells

    def action_gaps(self):
        self.write_lines(summary(self.report))
        self.query_one(RichLog).focus()

    def write_lines(self, lines):
        log = self.query_one(RichLog)
        log.clear()
        for line in lines:
            log.write(Text(line))
        log.scroll_home(animate=False)

    @on(DataTable.RowSelected)
    @on(DataTable.RowHighlighted)
    def show_details(self):
        i = self.query_one(ResultTable).result_index
        self.write_lines(details(self.report, i, self.metadata) if i < len(self.rows) else summary(self.report))

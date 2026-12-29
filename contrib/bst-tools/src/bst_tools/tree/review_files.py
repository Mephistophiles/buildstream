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
"""Artifact file review inside the snapshot inspector."""

import asyncio
import json
from threading import Event
from typing import ClassVar

from bst_tools.diff.artifacts import ArtifactComparison
from bst_tools.core.process import Cancelled
from bst_tools.core.ui import diff_text
from rich.text import Text
from textual import on
from textual.binding import Binding
from textual.screen import Screen
from textual.widgets import DataTable, Footer, Input, RichLog, Static

from .review_bindings import TreePair
from .result_table import ResultTable, compact_name


class ArtifactScreen(Screen):
    CSS = """
    #artifact-title { height: auto; max-height: 3; padding: 0 1; color: $accent; }
    #files { height: 36%; min-height: 4; }
    #file-detail { height: 1fr; padding: 0 1; }
    """
    BINDINGS: ClassVar = [
        ("escape", "back", "Back"),
        ("slash", "search", "Search"),
        Binding("enter", "preview", "Preview", priority=True),
        ("a", "analyze('abidiff')", "ABI"),
        ("b", "analyze('bloaty')", "Size"),
        ("d", "analyze('diffoscope')", "File detail"),
        Binding("D", "analyze('diffoscope', True)", "Archive detail", key_display="Shift+D"),
        ("v", "details", "Scroll details"),
        ("q", "quit", "Quit"),
        Binding("j", "row(1)", "Down", show=False),
        Binding("k", "row(-1)", "Up", show=False),
    ]

    def __init__(self, target, scope, name, attachment, binding="Manual association"):
        super().__init__()
        self.heading = f"{target} · {scope} · {name} · {binding}"
        self.attachment = attachment
        self.session = None
        self.busy = False
        self.cancelled = Event()
        self.report = None
        self.rows = []
        self.current = None
        self.ready = False

    def compose(self):
        yield Static(self.heading, id="artifact-title", markup=False)
        yield Input(id="file-search", placeholder="Filter artifact paths…")
        yield ResultTable(id="files", cursor_type="row", zebra_stripes=True)
        yield RichLog(id="file-detail", wrap=True, markup=False, highlight=False, min_width=1, auto_scroll=False)
        yield Footer()

    def on_mount(self):
        table = self.query_one(ResultTable)
        table.add_columns("Change", "Path")
        table.focus()
        if isinstance(self.attachment, dict):
            self.report = self.attachment
            self.populate()
        else:
            pair = self.attachment
            if isinstance(pair, TreePair):
                self.session = ArtifactComparison(
                    pair.before,
                    pair.after,
                    cas_trees=True,
                    cas_options={"directory": pair.directory, "database": pair.database},
                )
            else:
                self.session = ArtifactComparison(*pair, archives=True)
            self.cancelled = self.session.cancelled
            self.query_one(RichLog).write("Reading local artifact files…")
            self.run_worker(self.load_artifacts())

    def compare(self):
        self.session.load()
        return self.session.report()

    async def load_artifacts(self):
        try:
            report = await asyncio.to_thread(self.compare)
            if not self.cancelled.is_set():
                self.report = report
                self.populate()
        except (OSError, ValueError) as exc:
            if not self.cancelled.is_set():
                self.query_one(RichLog).write("Artifact comparison failed: " + str(exc))

    def close_session(self):
        self.ready = False
        if self.session is not None:
            self.session.close()
        else:
            self.cancelled.set()

    def on_unmount(self):
        self.close_session()

    def check_action(self, action, parameters):
        if isinstance(self.focused, Input) and action != "back":
            return False
        if action == "analyze":
            if self.busy or not self.ready or self.session is None:
                return False
            if len(parameters) > 1:
                return self.session.cas_options is None
            return bool(self.current and self.session.pair(self.current["path"], elf=parameters[0] != "diffoscope"))
        if action == "preview" and self.busy:
            return False
        if action in ("row", "preview") and not isinstance(self.focused, DataTable):
            return False
        return super().check_action(action, parameters)

    def action_back(self):
        if self.busy:
            self.close_session()
            self.dismiss()
        elif isinstance(self.focused, (Input, RichLog)):
            self.query_one(ResultTable).focus()
        else:
            self.dismiss()

    def action_quit(self):
        self.close_session()
        self.app.exit()

    def action_search(self):
        self.query_one(Input).focus()

    def action_details(self):
        self.query_one(RichLog).focus()

    def action_row(self, direction):
        table = self.query_one(ResultTable)
        if direction > 0:
            table.action_cursor_down()
        else:
            table.action_cursor_up()

    @on(Input.Changed, "#file-search")
    def populate(self):
        if self.report is None:
            return
        term = self.query_one(Input).value.casefold()
        self.rows = [item for item in self.report["changes"] if term in item["path"].casefold()]
        self.current = None
        self.query_one(ResultTable).set_results(len(self.rows), self.cells)
        self.ready = True
        self.show_file()

    def cells(self, index):
        item = self.rows[index]
        return Text(item["change"]), compact_name(item["path"], self.app.size.width - 18)

    @on(DataTable.RowHighlighted, "#files")
    def show_file(self):
        if not self.ready:
            return
        index = self.query_one(ResultTable).result_index
        record = self.rows[index] if index < len(self.rows) else None
        if record is not None and record is self.current:
            return
        self.current = record
        self.refresh_bindings()
        log = self.query_one(RichLog)
        log.clear()
        if record is None:
            log.write("No matching files." if self.report["changes"] else "No reported file changes.")
        else:
            path = record["path"]
            log.write(Text(path, style="bold"))
            log.write("Changed fields: " + json.dumps(record.get("fields", []), ensure_ascii=False))
            for key, label in (("old", "Before"), ("new", "After")):
                entry = record[key]
                log.write(
                    label
                    + "  "
                    + (json.dumps(entry, sort_keys=True, ensure_ascii=False) if entry is not None else "absent")
                )
            saved = self.report.get("text_diffs", {}).get(path)
            if saved:
                log.write(diff_text(saved))
            elif self.session:
                log.write("Enter for a text diff")
        for analysis in self.report.get("analyses", []):
            if analysis.get("path") is None or (record and analysis.get("path") == record["path"]):
                log.write(json.dumps(analysis, sort_keys=True, indent=2, ensure_ascii=False))
        log.scroll_home(animate=False)

    def action_analyze(self, tool, whole=False):
        parameters = (tool, True) if whole else (tool,)
        if not self.check_action("analyze", parameters):
            return
        path = None if whole else self.current["path"]
        self.busy = True
        self.refresh_bindings()
        self.query_one(RichLog).write(f"Running {tool}… Esc cancels and returns to the review.")
        self.run_worker(self.analyze(tool, path))

    async def analyze(self, tool, path):
        try:
            await asyncio.to_thread(self.session.analyze, tool, path)
            if self.ready:
                self.report["analyses"] = list(self.session.analyses.values())
                self.current = None
                self.show_file()
        except Cancelled:
            pass
        except (OSError, ValueError) as exc:
            if self.ready:
                self.query_one(RichLog).write(f"{tool} failed: {exc}")
        finally:
            self.busy = False
            if self.ready:
                self.refresh_bindings()

    def action_preview(self):
        if self.current and self.session:
            self.run_worker(self.preview(self.current), exclusive=True, group="preview")
        else:
            self.action_details()

    async def preview(self, record):
        try:
            text = await asyncio.to_thread(self.session.text_diff, record["path"])
        except (OSError, ValueError) as exc:
            text = "Cannot read preview: " + str(exc)
        if self.ready and not self.busy and self.current is record:
            log = self.query_one(RichLog)
            log.clear()
            log.write(Text(record["path"], style="bold"))
            log.write(diff_text(text))
            log.scroll_home(animate=False)
            log.focus()

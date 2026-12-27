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
"""Bound the number of Textual rows independently of the filtered result set."""

from typing import ClassVar

from rich.cells import cell_len
from rich.text import Text
from textual.binding import Binding
from textual.widgets import DataTable


def compact_name(name, width):
    """Keep the distinguishing filename visible after a long junction prefix."""
    width = max(15, width)
    if cell_len(name) <= width:
        return Text(name)
    prefix = width // 4
    return Text(name[:prefix] + "…" + name[-(width - prefix - 1) :])


class ResultTable(DataTable):
    PAGE_SIZE = 200
    DEFAULT_CSS = """
    ResultTable.paged { border-top: solid $primary-muted; }
    """
    BINDINGS: ClassVar = [
        Binding("left_square_bracket", "page(-1)", "Previous results", show=False),
        Binding("right_square_bracket", "page(1)", "Next results", show=False),
    ]
    offset = 0
    total = 0

    @property
    def result_index(self):
        return self.offset + self.cursor_row

    def set_results(self, total, cells, selected=0):
        self.total = total
        self.cells = cells
        self._show_page(selected)

    def _show_page(self, index):
        self.offset = index // self.PAGE_SIZE * self.PAGE_SIZE
        end = min(self.offset + self.PAGE_SIZE, self.total)
        self.set_class(self.total > self.PAGE_SIZE, "paged")
        self.border_title = Text(f"{self.offset + 1}–{end} / {self.total}   [ previous   ] next") if self.total else ""
        self.clear()
        for row in range(self.offset, end):
            self.add_row(*self.cells(row))
        if self.total:
            self.move_cursor(row=index - self.offset, animate=False)

    def action_page(self, direction):
        start = self.offset + direction * self.PAGE_SIZE
        if 0 <= start < self.total:
            self._show_page(start)

    def action_cursor_down(self):
        if self.cursor_row == self.row_count - 1 and self.result_index + 1 < self.total:
            self._show_page(self.result_index + 1)
        else:
            super().action_cursor_down()

    def action_cursor_up(self):
        if self.cursor_row == 0 and self.offset:
            self._show_page(self.offset - 1)
        else:
            super().action_cursor_up()

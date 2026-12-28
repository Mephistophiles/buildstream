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
"""Progressive disclosure for snapshot comparisons: overview, then one section's diff."""

from difflib import SequenceMatcher
import re

from bst_tools.core.ui import diff_text
from rich.text import Text
from textual import on
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Container, Horizontal, Vertical
from textual.widgets import DataTable, Footer, Header, Input, RichLog, Select, Static, Tab, Tabs

from .causes import describe
from .explain import CATEGORY_LABELS, analyze_pair, overview, sections, unified
from .input_diff import input_changes, render_inputs
from .result_table import ResultTable, compact_name


def word_diff_text(content):
    """Emphasize changed words inside each replacement block of a unified diff."""
    result = diff_text(content)
    removed, added = [], []

    def highlight_replacement():
        if removed and added:
            matcher = SequenceMatcher(None, [t[0] for t in removed], [t[0] for t in added])
            for tag, old_start, old_end, new_start, new_end in matcher.get_opcodes():
                if tag != "equal":
                    for _, start, stop in removed[old_start:old_end] + added[new_start:new_end]:
                        result.stylize("bold reverse", start, stop)
        removed.clear()
        added.clear()

    offset = 0
    for line in result.plain.splitlines(keepends=True):
        if line.startswith(("---", "+++", "@@")) or not line.startswith(("-", "+")):
            highlight_replacement()
        else:
            tokens = removed if line.startswith("-") else added
            for token in re.finditer(r"\w+|[^\S\n]+|[^\w\s]", line[1:]):
                tokens.append((token.group(), offset + 1 + token.start(), offset + 1 + token.end()))
        offset += len(line)
    highlight_replacement()
    return result


class DiffExplorer(App):
    TITLE = "Snapshot comparison"
    CSS = """
    Screen { background: $surface; }
    #summary { height: auto; padding: 0 1; color: $text-muted; }
    #warning { height: auto; max-height: 3; padding: 0 1; color: $warning; }
    #filters { height: 3; }
    #filters Tabs { width: 1fr; }
    #search { width: 28; }
    #body { layout: horizontal; height: 1fr; }
    #elements { width: 42%; border-right: solid $primary-muted; }
    #right { width: 1fr; }
    #selection { height: 2; padding: 0 1; text-style: bold; }
    #section { height: 3; }
    #diff { height: 1fr; padding: 0 1; }
    #body.compact { layout: vertical; }
    #body.compact #elements { width: 100%; height: 35%; border-right: none; }
    #body.compact #right { width: 100%; height: 1fr; }
    """
    BINDINGS = [
        ("q", "quit", "Quit"),
        ("m", "semantic", "Reachability"),
        ("slash", "search", "Search"),
        ("0", "filter('all')", "All"),
        ("1", "filter('local')", "Inputs"),
        ("2", "filter('dependency')", "Deps"),
        ("3", "filter('unknown')", "Unexplained"),
        ("f", "sections", "Section"),
        ("c", "context", "More context"),
        ("h", "history", "YAML history"),
        Binding("j", "down", "Down", show=False),
        Binding("k", "up", "Up", show=False),
        Binding("escape", "back", "Elements", show=False),
    ]

    def __init__(
        self,
        old,
        new,
        *,
        fields=None,
        show_all=False,
        labels=("before", "after"),
        semantic=False,
        semantic_scope="all",
        semantic_targets=None,
        semantic_model=None,
        history=False,
        grouped=False,
    ):
        super().__init__()
        self.fields = fields
        self.grouped = grouped
        self.show_all = show_all
        self.full_context = False
        self.show_history = history
        self.semantic_start = semantic
        self.semantic_scope = semantic_scope
        self.semantic_targets = semantic_targets
        self.set_comparison(old, new, semantic_model, labels)

    def set_comparison(self, old, new, semantic_model, labels, report=None):
        self.old, self.new = old, new
        self.adjacency = semantic_model.adjacency if semantic_model else (old.adjacency(), new.adjacency())
        self.report = report or analyze_pair(
            old, new, model=semantic_model, fields=self.fields, limit=100, grouped=self.grouped
        )
        self.group_filter = "all"
        self.records = {r["name"]: r for r in self.report["records"]}
        self.labels = labels
        self.targets = set(old.targets) | set(new.targets)
        self.category = "all"
        self.selected_name = None
        self.row_names = []
        self.semantic_model = semantic_model

    def compose(self) -> ComposeResult:
        yield Header()
        yield from self.context_controls()
        counts = self.report["summary"]
        yield Static(
            f"{len(self.records)} changed elements  ·  "
            f"{counts.get('local', 0)} observed inputs  ·  "
            f"{counts.get('dependency', 0)} dependency candidates  ·  "
            f"{counts.get('unknown', 0)} unexplained",
            id="summary",
            markup=False,
        )
        warnings = self.report["warnings"]
        yield Static(
            "\n".join(warnings[1:]) or "Dependency candidates indicate correlation; inspect evidence below.",
            id="warning",
            markup=False,
        )
        if self.grouped:
            options = [("All candidate causes", "all")]
            options += [
                (Text(f"#{g['id']}  ({g['count']})  {describe(g['evidence'])}"), str(g["id"]))
                for g in self.report["groups"]
            ]
            options.append((f"Unexplained ({len(self.report['unexplained'])})", "unexplained"))
            yield Select(options, id="cause", value="all", allow_blank=False)
        with Horizontal(id="filters"):
            yield Tabs(
                Tab("All", id="all"),
                Tab("Inputs", id="local"),
                Tab("Dependencies", id="dependency"),
                Tab("Unexplained", id="unknown"),
                active=self.category,
                id="categories",
            )
            yield Input(placeholder="Filter element names…", id="search")
        with Container(id="body"):
            yield ResultTable(id="elements", cursor_type="row")
            with Vertical(id="right"):
                yield Static("Snapshot context", id="selection", markup=False)
                yield Select(
                    [("Overview", "overview"), ("Snapshot context", "context")],
                    value="overview",
                    allow_blank=False,
                    id="section",
                )
                yield RichLog(id="diff", min_width=1, wrap=True, markup=False, highlight=False, auto_scroll=False)
        yield Footer()

    def context_controls(self):
        return ()

    def extra_sections(self, name):
        return []

    def visible_names(self, names):
        return names

    def initialize_table(self):
        self.sub_title = f"{self.labels[0]} → {self.labels[1]}"
        self.query_one(DataTable).add_columns("Element", "Evidence")
        self.populate()
        self.query_one(DataTable).focus()
        self.query_one("#body").set_class(self.size.width < 110, "compact")

    async def on_mount(self):
        self.initialize_table()
        if self.semantic_start:
            await self.action_semantic()

    def on_resize(self, event):
        if self.is_mounted:
            self.query_one("#body").set_class(event.size.width < 110, "compact")

    def check_action(self, action, parameters):
        if len(self.screen_stack) > 1 and action in {
            "filter",
            "search",
            "sections",
            "context",
            "back",
            "down",
            "up",
            "semantic",
            "history",
        }:
            return False
        if isinstance(self.focused, Input) and action != "back":
            return False
        return super().check_action(action, parameters)

    async def action_semantic(self):
        from .semantic import SemanticDiff
        from .semantic_tui import SemanticScreen

        if self.semantic_model is None:
            self.semantic_model = SemanticDiff(self.old, self.new, self.semantic_targets)
        await self.push_screen(SemanticScreen(self.semantic_model, scope=self.semantic_scope, show_all=self.show_all))

    @on(Select.Changed, "#cause")
    def select_cause(self, event):
        if event.value is not Select.BLANK and self.group_filter != event.value:
            self.group_filter = event.value
            self.populate()

    def populate(self):
        table = self.query_one(ResultTable)
        previous = self.selected_name
        query = self.query_one(Input).value.casefold()
        priority = {"local": 0, "unknown": 1, "structural": 2, "dependency": 3, "unchanged": 4}
        names = set(self.records)
        if self.category == "all":
            names.update(self.targets)
            if self.show_all:
                names |= self.old.nodes.keys() | self.new.nodes.keys()
        names = self.visible_names(names)
        if self.group_filter == "unexplained":
            names.intersection_update(self.report["unexplained"])
        elif self.group_filter != "all":
            group = self.report["groups"][int(self.group_filter) - 1]
            names.intersection_update(group["elements"] + group["consumers"])
        self.row_names = sorted(
            (
                name
                for name in names
                if query in name.casefold()
                and (self.category == "all" or self.records[name]["category"] == self.category)
            ),
            key=lambda name: (
                name not in self.targets,
                priority[self.records.get(name, {}).get("category", "unchanged")],
                name,
            ),
        )
        index = self.row_names.index(previous) if previous in self.row_names else 0
        table.set_results(len(self.row_names), self.element_cells, index)
        self.choose(self.row_names[index] if self.row_names else None)

    def evidence_label(self, name):
        record = self.records.get(name)
        label = CATEGORY_LABELS[record["category"]] if record else "Unchanged"
        if name in self.targets:
            label = "Target · " + label
        if record and record["consumers"]:
            label += f" · {record['consumer_count']} consumers"
        return label

    def element_cells(self, index):
        name = self.row_names[index]
        width = self.size.width if self.size.width < 110 else int(self.size.width * 0.42)
        return compact_name(name, width - 25), Text(self.evidence_label(name))

    @on(DataTable.RowHighlighted, "#elements")
    def selected(self, event):
        index = self.query_one("#elements", ResultTable).result_index
        if index < len(self.row_names) and self.row_names[index] != self.selected_name:
            self.choose(self.row_names[index])

    def choose(self, name):
        self.selected_name = name
        self.query_one("#selection", Static).update(name or "Snapshot context / no matching elements")
        options = [("Overview", "overview")]
        if name is not None:
            options += self.extra_sections(name)
            options += [("Diff · " + section, section) for section in sections(self.old, self.new, name, self.fields, adjacency=self.adjacency)]
            record = self.records.get(name)
            if record and record.get("input_change_count"):
                options.append(("Input sources · h toggles history", "sources"))
            if record and record["candidates"]:
                options.append(("Dependency candidates", "candidates"))
            if record and record["consumers"]:
                options.append(("Changed consumers", "consumers"))
        options.append(("Snapshot context", "context"))
        select = self.query_one("#section", Select)
        select.set_options(options)
        select.value = (
            "sources" if self.show_history and any(value == "sources" for _, value in options) else "overview"
        )
        self.render_detail()

    @on(Select.Changed, "#section")
    def section_changed(self, event):
        if event.value is not Select.BLANK:
            self.render_detail()

    def render_detail(self):
        log = self.query_one(RichLog)
        log.clear()
        section = self.query_one("#section", Select).value
        name = self.selected_name
        record = self.records.get(name)
        if section == "overview":
            if name in self.targets:
                for side, graph in (("Before", self.old), ("After", self.new)):
                    node = graph.nodes.get(name)
                    if node is None:
                        log.write(f"{side}: element absent")
                    else:
                        role = "target" if name in graph.targets else "dependency"
                        log.write(f"{side}: {role} · {node['kind']} · key {node['key'] or 'unresolved'}")
            if record:
                if self.grouped:
                    for number in record["group_ids"]:
                        group = self.report["groups"][number - 1]
                        relation = "Observed" if name in group["elements"] else "Candidate"
                        log.write(Text(f"{relation} #{number}  {describe(group['evidence'])}"))
                    if not record["group_ids"]:
                        log.write("No supported root cause found.")
                log.write(overview(record))
                previews = [s for s in sections(self.old, self.new, name, self.fields, adjacency=self.adjacency) if s != "key"]
                if previews:
                    log.write("\nSection diffs · f opens a full diff\n")
                    # Share the overview's line budget so a large section can't hide later changes.
                    line_limit = 45 // len(previews)
                    for changed_section in previews:
                        lines = unified(self.old, self.new, name, changed_section, fields=self.fields, adjacency=self.adjacency).splitlines()
                        log.write(word_diff_text("\n".join(lines[:line_limit])))
                        if len(lines) > line_limit:
                            log.write(f"… Select {changed_section} for the full diff.")
                if record.get("input_changes"):
                    log.write("\nInput sources · choose Sources for all inputs; h toggles YAML history\n")
                    log.write(render_inputs(record["input_changes"], limit=2, source_limit=3))
            else:
                log.write("No changes in the selected comparison." if name else "No matching changed elements.")
                log.write("\n" + "\n".join(self.report["warnings"]))
                log.write(word_diff_text(unified(self.old, self.new, None, "context")))
        elif section == "sources" and name is not None:
            changes, _ = input_changes(self.old, self.new, name, history=self.show_history)
            log.write(render_inputs(changes, history=self.show_history, limit=None, source_limit=None))
        elif section in ("candidates", "consumers") and record:
            if section == "candidates":
                log.write(
                    f"Build input candidates: {record['candidate_count']} (showing {len(record['candidates'])}).\n"
                    "Causality is not proven. Full lists: --explain --format json.\n"
                )
                for candidate in record["candidates"]:
                    log.write(candidate["name"] + " — " + candidate["reason"])
            else:
                log.write(
                    f"Changed consumers: {record['consumer_count']} (showing {len(record['consumers'])}).\n"
                    "Full lists: --explain --format json.\n"
                )
                for consumer in record["consumers"]:
                    log.write(consumer)
        elif section == "context":
            log.write("\n".join(self.report["warnings"]) + "\n")
            log.write(word_diff_text(unified(self.old, self.new, None, "context", full=self.full_context)))
        elif name is not None and section is not Select.BLANK:
            log.write(
                word_diff_text(unified(self.old, self.new, name, section, full=self.full_context, fields=self.fields, adjacency=self.adjacency))
            )
            if record and section in ("config", "vars", "env", "public"):
                changes, _ = input_changes(self.old, self.new, name, history=self.show_history)
                changes = [
                    change
                    for change in changes
                    if change["path"].startswith("/" + section + "/") or change["path"] == "/" + section
                ]
                log.write("\n" + render_inputs(changes, history=self.show_history))

        log.scroll_home(animate=False)

    @on(Input.Changed, "#search")
    def search_changed(self, event):
        self.populate()

    @on(Tabs.TabActivated, "#categories")
    def tab_changed(self, event):
        if event.tab.id != self.query_one("#categories", Tabs).active:
            return
        self.category = event.tab.id
        if self.is_mounted:
            self.populate()

    def action_filter(self, category):
        self.query_one(Tabs).active = category
        self.query_one(DataTable).focus()

    def action_search(self):
        self.query_one(Input).focus()

    def action_sections(self):
        self.query_one("#section", Select).focus()
        self.query_one("#section", Select).action_show_overlay()

    def action_context(self):
        self.full_context = not self.full_context
        self.notify("Full context" if self.full_context else "3 lines of context")
        self.render_detail()

    def action_history(self):
        self.show_history = not self.show_history
        if self.selected_name and self.records.get(self.selected_name, {}).get("input_change_count"):
            self.query_one("#section", Select).value = "sources"
        self.notify("YAML history expanded" if self.show_history else "Compact input sources")
        self.render_detail()

    def action_back(self):
        self.query_one(DataTable).focus()

    def action_down(self):
        self.query_one(DataTable).action_cursor_down()

    def action_up(self):
        self.query_one(DataTable).action_cursor_up()

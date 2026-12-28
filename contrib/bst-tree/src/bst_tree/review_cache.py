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
"""Browse cache audit evidence and open the exact snapshot pair behind a job."""

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar

from rich.text import Text
from textual import on
from textual.binding import Binding
from textual.screen import Screen
from textual.widgets import DataTable, Footer, Input, RichLog, Static

from .explain import analyze_pair
from .result_table import ResultTable, compact_name
from .semantic import SemanticDiff
from .traversal import walk


@dataclass
class Comparison:
    model: SemanticDiff
    report: dict
    log: dict
    labels: tuple[str, str]
    roots: list[str]
    target: str
    name: str | None
    section: str


def comparison(series, before, after, targets, name, section, grouped):
    old, new, log, labels = series.load(before, after)
    roots = list(dict.fromkeys(targets or sorted(set(old.targets) | set(new.targets))))
    roots = [r for r in roots if r in old.nodes or r in new.nodes]
    if not roots:
        raise ValueError("No selected target in these snapshots.")
    common = [n for n in roots if n in old.nodes and n in new.nodes]
    model = SemanticDiff(old, new, common, with_consumers=True)
    target = next((r for r in roots if r in new.targets), roots[0])
    if name:
        for graph, adjacency in reversed(list(zip(model.graphs, model.adjacency))):
            parents = walk(adjacency, targets or graph.targets, destination=name)
            state = (name, "all")
            if state in parents:
                while parents[state] is not None:
                    state = parents[state]
                target = state[0]
                break
        else:
            raise ValueError("No path from a selected root in either snapshot.")
    report = analyze_pair(old, new, model=model, limit=100, grouped=grouped)
    return Comparison(model, report, log, labels, roots, target, name, section)


def unverified(job):
    return job["evidence"] not in ("full", "prefix")


class CacheScreen(Screen):
    CSS = """
    #cache-summary { height: auto; max-height: 4; padding: 0 1; color: $accent; }
    #cache-list { height: 38%; min-height: 4; }
    #cache-detail { height: 1fr; padding: 0 1; }
    """
    BINDINGS: ClassVar = [
        ("escape", "back", "Back"),
        ("slash", "search", "Search"),
        ("r", "filter('repeats')", "Repeats"),
        ("s", "filter('runs')", "Runs"),
        ("p", "filter('pulls')", "Pulls"),
        ("u", "filter('unverified')", "Unverified"),
        ("0", "filter('all')", "All jobs"),
        ("v", "previous", "Previous pair"),
        ("i", "follow('inputs')", "Inputs"),
        ("d", "follow('routes')", "Paths"),
        Binding("K", "follow('keys')", "Keys", key_display="Shift+K"),
        Binding("enter", "follow('keys')", "Compare", priority=True),
        Binding("j", "row(1)", "Down", show=False),
        Binding("k", "row(-1)", "Up", show=False),
    ]

    def __init__(self, series):
        super().__init__()
        self.series = series
        self.mode, self.term, self.cursor, self.previous = series.selection
        self.rows = []
        self.loading = False

    def compose(self):
        yield Static(id="cache-summary", markup=False)
        yield Input(value=self.term, placeholder="Filter by element, key or snapshot…", id="cache-search")
        yield ResultTable(id="cache-list", cursor_type="row", zebra_stripes=True)
        yield RichLog(id="cache-detail", wrap=True, markup=False, highlight=False, min_width=1, auto_scroll=False)
        yield Footer()

    def on_mount(self):
        table = self.query_one(ResultTable)
        table.add_columns("Run", "Action", "Evidence", "Time", "Element / snapshot")
        table.focus()
        self.populate(self.cursor)

    @on(Input.Changed)
    def search_changed(self, event):
        if event.value != self.term:
            self.term = event.value
            self.populate()

    def populate(self, cursor=0):
        runs = self.series.runs
        term = self.term.casefold()
        if self.mode == "runs":
            self.rows = [(i, None) for i, run in enumerate(runs, 1) if term in run["snapshot"].casefold()]
        else:
            self.rows = [
                (i, j)
                for i, j in self.series.jobs
                if (
                    self.mode == "all"
                    or self.mode == "repeats"
                    and "repeat" in j
                    or self.mode == "pulls"
                    and j["action"] == "pull"
                    or self.mode == "unverified"
                    and unverified(j)
                )
                and (
                    not term
                    or term in j["element"].casefold()
                    or term in (j["key"] or "")
                    or term in j["logged_key"].casefold()
                    or term in runs[i - 1]["snapshot"].casefold()
                )
            ]
        s = self.series.report["summary"]
        rate = s["local_availability"]
        availability = "?" if rate is None else f"{rate:.1%}"
        self.query_one("#cache-summary", Static).update(
            f"Cache · {s['runs']} runs · {s['incomplete_sessions']} incomplete · {availability} locally available\n"
            f"Repeats · {s['full_repeats']} full ({s['full_repeat_seconds']:g}s) · "
            f"{s['prefix_repeats']} prefix ({s['prefix_repeat_seconds']:g}s) · {s['pulls']} pulls\n"
            f"{self.mode.title()} · {len(self.rows)} listed · 0 all / r repeats / p pulls / u unverified / s runs"
        )
        self.query_one(ResultTable).set_results(len(self.rows), self.cells, cursor)
        self.show_details()

    def cells(self, index):
        number, job = self.rows[index]
        width = self.app.size.width - 44
        if job is None:
            run = self.series.runs[number - 1]
            elapsed = run["elapsed_seconds"]
            return (
                str(number),
                "session",
                run["session"],
                "?" if elapsed is None else f"{elapsed:g}s",
                compact_name(Path(run["snapshot"]).name, width),
            )
        return (
            str(number),
            "repeat" if "repeat" in job else job["action"],
            job.get("repeat", job["evidence"]),
            f"{job['seconds']:g}s",
            compact_name(job["element"], width),
        )

    def selected(self):
        index = self.query_one(ResultTable).result_index
        if index < len(self.rows):
            after, job = self.rows[index]
            before = max(1, after - 1)
            if job and not self.previous:
                before = job.get("prior_build_run", before)
            return before, after, job

    @on(DataTable.RowHighlighted)
    def show_details(self):
        log = self.query_one(RichLog)
        log.clear()
        selected = self.selected()
        if not selected:
            log.write("No matching rows. Press s for runs, including runs without successful jobs.")
            return
        before, after, job = selected
        run = self.series.runs[after - 1]
        mode = "use matching run" if self.previous else "use previous run"
        log.write(Text(f"Enter #{before} → #{after} · v {mode} · i inputs · d paths", style="bold"))
        if job:
            log.write(Text(job["element"], style="bold"))
            if "repeat" in job:
                total = self.series.totals[job["element"], job["key"]]
                log.write(
                    f"Repeat of #{job['prior_build_run']} ({job['repeat']}) · key total {total['count']} repeats, {total['seconds']:g}s"
                )
            if unverified(job):
                log.write("Excluded from repeated work · " + job["evidence"])
            if after > 1:
                log.write(
                    f"Since #{after - 1} · key {job['transition']} · state {job['previous_state'] or '?'} → {job['state'] or '?'}"
                )
            log.write(f"Run #{after} · {job['state'] or 'unknown state'} · plan {job['prediction'] or '?'}")
            log.write("Key   " + (job["key"] or "?"))
            if job["evidence"] == "full":
                log.write("Log matches the full snapshot key.")
            else:
                log.write(f"Logged   {job['logged_key'] or '?'} ({job['evidence']})")
            if job["prior_pull_status"]:
                log.write("Prior pull   " + job["prior_pull_status"])
            if "last_pull_run" in job:
                log.write(f"Last successful pull   #{job['last_pull_run']}")
        counts = run["counts"]
        log.write(
            f"Run #{after} · {run['session']} · {counts.get('builds', 0)} builds · {counts.get('pulls', 0)} pulls"
        )
        if job is None:
            log.write("Targets   " + ", ".join(run["targets"]))
            if run["has_cache_state"]:
                log.write(
                    f"Pre-build plan   {counts['planned_cached']} cached · {counts['planned_build']} pending · "
                    f"{counts['planned_blocked']} blocked · {counts['planned_unknown']} unknown"
                )
            else:
                log.write("Pre-build cache states unavailable.")
            log.write(
                f"Builds {counts.get('build_seconds', 0):g}s · pulls {counts.get('pull_seconds', 0):g}s · "
                f"repeats {counts.get('repeat_seconds', 0):g}s"
            )
            log.write(f"{counts['failed']} failed · {counts['skipped']} skipped · {counts['unobserved']} unobserved")
        log.write("Snapshot   " + run["snapshot"])
        log.write("Log   " + run["log"])
        log.scroll_home(animate=False)

    def check_action(self, action, parameters):
        if self.loading:
            return False
        if action in ("row", "follow", "filter", "previous"):
            return isinstance(self.focused, DataTable)
        return action == "back" or not isinstance(self.focused, Input)

    def action_filter(self, mode):
        self.mode = mode
        self.populate()

    def action_search(self):
        self.query_one(Input).focus()

    def action_previous(self):
        self.previous = not self.previous
        self.show_details()

    def action_row(self, direction):
        table = self.query_one(ResultTable)
        if direction > 0:
            table.action_cursor_down()
        else:
            table.action_cursor_up()

    def remember(self):
        self.series.selection = self.mode, self.term, self.query_one(ResultTable).result_index, self.previous

    def action_back(self):
        if isinstance(self.focused, Input):
            self.query_one(ResultTable).focus()
        else:
            self.remember()
            self.dismiss()

    async def action_follow(self, section):
        selected = self.selected()
        if not selected:
            return
        before, after, job = selected
        self.loading = True
        self.query_one("#cache-summary", Static).update(f"Comparing runs #{before} → #{after}…")
        try:
            result = await asyncio.to_thread(
                comparison,
                self.series,
                before,
                after,
                self.app.plan_targets,
                job["element"] if job else None,
                section,
                self.app.grouped,
            )
        except (ValueError, OSError) as exc:
            self.populate(self.query_one(ResultTable).result_index)
            self.notify(str(exc), severity="error")
            return
        finally:
            self.loading = False
        self.remember()
        self.dismiss(result)

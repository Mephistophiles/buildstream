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
"""Keyboard-driven review with one target and element shared by all sections."""

import itertools
from typing import ClassVar

from rich.text import Text
from textual import on
from textual.binding import Binding
from textual.containers import Horizontal
from textual.widgets import DataTable, Input, RichLog, Select, Static, Tabs

from .review_bindings import TreePair, binding_label
from .diff_tui import DiffExplorer, word_diff_text
from .explain import overview, unified
from .input_diff import input_changes, location, render_inputs
from .keygraph import members
from .model import DETAIL_FIELDS
from .result_table import compact_name
from .semantic import LABELS, SemanticDiff
from .semantic_tui import SemanticScreen
from .traversal import SCOPES, path_to, walk


class ReviewRoutes(SemanticScreen):
    BINDINGS: ClassVar = [Binding("enter", "use_element", "Review element", priority=True)]

    def check_action(self, action, parameters):
        if action == "use_element":
            return isinstance(self.focused, DataTable) and self.selected_name is not None
        return super().check_action(action, parameters)

    def action_use_element(self):
        self.dismiss((self.target, self.scope, self.records[self.selected_name]["name"]))


class ReviewApp(DiffExplorer):
    TITLE = "bst-review"
    CSS = (
        DiffExplorer.CSS
        + """
    #review-controls { height: 3; }
    #review-target { width: 1fr; }
    #review-scope { width: 20; }
    #summary { height: 1; }
    #warning { display: none; }
    #body.compact #elements { min-height: 4; }
    #body.compact #selection { height: 1; }
    """
    )
    BINDINGS: ClassVar = [
        ("t", "pick('target')", "Target"),
        ("s", "pick('scope')", "Scope"),
        ("d", "show('routes')", "Deps"),
        ("i", "show('inputs')", "Inputs"),
        Binding("K", "show('keys')", "Keys", key_display="Shift+K"),
        ("p", "plans", "Plans"),
        ("b", "cache", "Cache"),
        ("a", "artifacts", "Artifacts"),
        Binding("enter", "focus_detail", "Details", show=False, priority=True),
    ]

    def __init__(
        self, old, new, *, targets=None, scope="all", artifacts=None,
        plan_targets=None, planning=None, build_log=None, series=None, **kwargs
    ):
        self.series = series
        self.plan_targets = plan_targets
        self.planning = planning or {}
        self.build_log = build_log
        self.plan_selection = None
        self.plans = None
        self.roots = targets or sorted(set(old.targets) | set(new.targets))
        self.target = self.roots[0]
        self.scope = scope
        self.artifacts = artifacts or {}
        common = [n for n in self.roots if n in old.nodes and n in new.nodes]
        super().__init__(old, new, semantic_model=SemanticDiff(old, new, common, with_consumers=True), **kwargs)
        self.update_context()

    def on_mount(self):
        if self.series is not None:
            self.call_after_refresh(self.action_cache)

    def context_controls(self):
        with Horizontal(id="review-controls"):
            yield Select(
                [(compact_name(name, self.size.width - 28), name) for name in self.roots],
                id="review-target",
                value=self.target,
                allow_blank=False,
            )
            yield Select(
                [("Scope · " + scope, scope) for scope in SCOPES],
                id="review-scope",
                value=self.scope,
                allow_blank=False,
            )

    def update_context(self):
        self.targets = {self.target}
        self.paths = [walk(adj, [self.target], self.scope) for adj in self.adjacency]
        before, after = ({name for name, _ in parents} for parents in self.paths)
        self.in_scope = before | after
        self.effects = {name: "Entered scope" for name in after - before}
        self.effects.update({name: "Left scope" for name in before - after})
        if self.target in self.semantic_model.targets:
            for effect, mask in self.semantic_model.masks(self.target, self.scope).items():
                if effect != "unchanged":
                    for name in members(mask, self.semantic_model.names):
                        self.effects[name] = LABELS[effect]

    def visible_names(self, names):
        if self.category == "all":
            if self.plan_selection:
                names.add(self.plan_selection)
            names.update(self.effects)
            names.update(self.artifacts)
        return names & self.in_scope

    def evidence_label(self, name):
        labels = []
        if name in self.artifacts:
            labels.append("Artifact")
        if name in self.effects:
            labels.append(self.effects[name])
        if name in self.records or not labels:
            labels.append(super().evidence_label(name))
        return " · ".join(labels)

    def choose(self, name):
        section = self.query_one("#section", Select)
        previous = section.value
        super().choose(name)
        if not name:
            return
        if previous in ("inputs", "routes", "keys", "artifacts") and not (
            self.show_history and section.value == "sources"
        ):
            section.value = previous
        elif name not in self.records and name in self.artifacts:
            section.value = "artifacts"
        elif name not in self.records and name in self.effects:
            section.value = "routes"

    def extra_sections(self, name):
        return [
            ("Dependencies and paths · d", "routes"),
            ("Resolved inputs · i", "inputs"),
            ("Cache keys · Shift+K", "keys"),
            ("Artifacts · a", "artifacts"),
        ]

    def populate(self):
        super().populate()
        extra = (
            "b cache · p plans" if self.series is not None
            else f"{len(self.in_scope.intersection(self.artifacts))} artifact pairs"
        )
        self.query_one("#summary", Static).update(
            f"{len(self.row_names)} listed · {len(self.in_scope)} in scope · {len(self.effects)} closure changes · {extra}"
        )

    @on(Select.Changed, "#review-target")
    @on(Select.Changed, "#review-scope")
    def changed_context(self, event):
        if event.value is Select.BLANK:
            return
        target = self.query_one("#review-target", Select).value
        scope = self.query_one("#review-scope", Select).value
        if (target, scope) != (self.target, self.scope):
            self.target, self.scope = target, scope
            self.selected_name = None
            self.update_context()
            self.populate()

    def check_action(self, action, parameters):
        if action == "cache" and self.series is None:
            return False
        if action in ("show", "pick", "artifacts", "plans", "cache", "focus_detail"):
            if len(self.screen_stack) > 1 or isinstance(self.focused, Input):
                return False
            if action == "focus_detail":
                return isinstance(self.focused, DataTable)
        return super().check_action(action, parameters)

    def action_pick(self, control):
        select = self.query_one("#review-" + control, Select)
        select.focus()
        select.action_show_overlay()

    def action_show(self, section):
        if self.selected_name:
            self.query_one("#section", Select).value = section

    def action_focus_detail(self):
        self.query_one("#diff", RichLog).focus()

    async def action_semantic(self):
        if self.target not in self.semantic_model.targets:
            self.action_show("routes")
            self.notify("This target exists in only one snapshot.")
            return
        screen = ReviewRoutes(self.semantic_model, scope=self.scope, show_all=self.show_all)
        screen.target = self.target
        if self.selected_name:
            roles = self.semantic_model.roles(self.target, self.selected_name, self.scope)
            role = next(iter(roles[1] or roles[0]), None)
            if role:
                screen.selected_name = self.selected_name + ("@" + role if self.scope == "all" else "")
        await self.push_screen(screen, self.follow_route)

    def follow_route(self, selection):
        if not selection:
            return
        self.target, self.scope, self.selected_name = selection
        self.query_one("#review-target", Select).value = self.target
        self.query_one("#review-scope", Select).value = self.scope
        self.update_context()
        self.category = "all"
        self.query_one("#categories", Tabs).active = "all"
        self.query_one("#search", Input).value = ""
        if self.grouped:
            self.group_filter = "all"
            self.query_one("#cause", Select).value = "all"
        self.populate()
        self.query_one("#elements", DataTable).focus()

    def action_cache(self):
        from .review_cache import CacheScreen

        self.push_screen(CacheScreen(self.series), self.follow_cache)

    async def follow_cache(self, selection):
        if not selection:
            return
        self.set_comparison(*selection.model.graphs, selection.model, selection.labels, selection.report)
        self.build_log, self.plans = selection.log, None
        self.roots, self.target = selection.roots, selection.target
        self.plan_selection = self.selected_name = selection.name
        self.update_context()
        if selection.name and selection.name not in self.in_scope:
            self.scope = "all"
            self.update_context()
        await self.recompose()
        self.initialize_table()
        if selection.name:
            self.action_show(selection.section)

    def action_plans(self):
        from .review_plans import PlanScreen

        self.push_screen(PlanScreen(), self.follow_plan)

    def follow_plan(self, selection):
        if not selection:
            return
        target, name, section = selection
        self.plan_selection = name
        scope = self.scope if target == self.target and name in self.in_scope else "all"
        self.follow_route((target, scope, name))
        self.action_show(section)

    def action_artifacts(self):
        if self.selected_name not in self.artifacts:
            self.action_show("artifacts")
            return
        from .review_files import ArtifactScreen

        self.push_screen(
            ArtifactScreen(self.target, self.scope, self.selected_name, self.artifacts[self.selected_name],
                           binding_label(self.selected_name, self.artifacts[self.selected_name], self.old, self.new))
        )

    def render_detail(self):
        name = self.selected_name
        section = self.query_one("#section", Select).value
        if name is None or section not in ("routes", "inputs", "keys", "artifacts"):
            super().render_detail()
            return
        log = self.query_one("#diff", RichLog)
        log.clear()
        log.write(Text(f"{self.target} · {self.scope} · {name}", style="bold"))
        if section == "routes":
            self.write_routes(log, name)
        elif section == "inputs":
            self.write_inputs(log, name)
        elif section == "keys":
            for side, graph in (("Before", self.old), ("After", self.new)):
                key = (graph.nodes[name]["key"] or "unresolved") if name in graph.nodes else "absent"
                log.write(f"{side}   {key}")
            if name in self.records:
                log.write(overview(self.records[name]))
            log.write("\n" + "\n".join(self.report["warnings"]))
        else:
            attachment = self.artifacts.get(name)
            if attachment is None:
                log.write(
                    "No artifact pair attached. Pass --artifact-report ELEMENT REPORT.json, --archives ELEMENT BEFORE.tar AFTER.tar or --cas-trees ELEMENT OLD_DIGEST NEW_DIGEST. A cache key alone does not describe file changes."
                )
            else:
                log.write(binding_label(name, attachment, self.old, self.new))
                log.write("Press a to inspect file changes.")
                if isinstance(attachment, dict):
                    log.write(f"{len(attachment['changes'])} reported files")
                elif isinstance(attachment, TreePair):
                    log.write(f"Local CAS   {attachment.before} → {attachment.after}")
                else:
                    log.write(" → ".join(attachment))
        log.scroll_home(animate=False)

    def write_routes(self, log, name):
        log.write(self.effects.get(name, "No change in reachability or role."))
        for side, parents, graph in zip(("Before", "After"), self.paths, (self.old, self.new)):
            path = path_to(parents, name, self.scope)
            if not path:
                log.write(f"{side}   " + ("absent" if name not in graph.nodes else "outside scope"))
                continue
            log.write(side + "   " + path[0])
            for parent, child in itertools.pairwise(path):
                types = "/".join(sorted(graph.edges[parent, child]))
                origin = (graph.provenance or {}).get(parent, {}).get("dependency_origins", {}).get(child)
                log.write(f"  → {child} [{types}]" + ("  " + location(origin) if origin else ""))
        log.write("\nDirect declarations (all roles)")
        log.write(
            word_diff_text(
                unified(self.old, self.new, name, "dependencies", full=self.full_context, adjacency=self.adjacency)
            )
        )

    def write_inputs(self, log, name):
        if self.old.details is None or self.new.details is None:
            log.write("Capture --details or --provenance on both sides to compare inputs.")
            return
        changes, _ = input_changes(self.old, self.new, name, history=self.show_history)
        if not changes:
            log.write("No changes in resolved inputs.")
        for field in DETAIL_FIELDS:
            if any(change["path"].split("/")[1] == field for change in changes):
                log.write(word_diff_text(unified(self.old, self.new, name, field, full=self.full_context)))
        if changes:
            log.write(render_inputs(changes, history=self.show_history, limit=None, source_limit=None))

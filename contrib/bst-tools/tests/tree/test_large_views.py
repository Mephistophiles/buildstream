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
from dataclasses import replace

import pytest
from .test_core import node
from textual.widgets import Input, Select

from bst_tools.tree.closure_tui import ClosureDiffApp
from bst_tools.tree.diff_tui import DiffExplorer
from bst_tools.tree.keygraph import members
from bst_tools.tree.model import Graph
from bst_tools.tree.result_table import ResultTable
from bst_tools.tree.semantic import SemanticDiff


def wide(count):
    prefix = "integration-sdk.bst:packages/targets/aarch64/production/components/"
    targets = [prefix + name for name in ("app.bst", "sdk.bst")]
    names = [prefix + f"lib-{i:05}.bst" for i in range(count)]
    old = Graph(
        targets, {n: node() for n in targets + names}, {(t, n): frozenset(["run"]) for t in targets for n in names}, {}
    )
    return old, replace(old, edges={}), names


def test_dense_mask_order_and_limits():
    names = list(range(50000))
    selected = names[1::3]
    mask = sum(1 << n for n in selected)
    assert members(mask, names) == selected
    assert members(mask, names, 4) == selected[:4]
    assert members(mask, names, 0) == []


def test_role_records_preserve_order_types_and_counts():
    old, new, names = wide(1000)
    target = old.targets[0]
    new.edges[target, names[0]] = frozenset(["build"])
    new.edges[target, names[-1]] = frozenset(["run"])
    model = SemanticDiff(old, new)
    for show_all in (True, False):
        assert model.role_records(target, "all", show_all=show_all) == [
            dict(item, role=role)
            for role in ("build", "run")
            for item in model.changes(target, role, show_all=show_all)
        ]


@pytest.mark.parametrize("combined", [False, True])
async def test_paged_results_search_every_row_and_keep_selection(combined):
    old, new, names = wide(2 * ResultTable.PAGE_SIZE + 3)
    model = SemanticDiff(old, new)
    app = DiffExplorer(old, new, semantic=True, semantic_model=model) if combined else ClosureDiffApp(model)
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        screen = app.screen
        table = screen.query_one(ResultTable)

        def selected():
            return screen.selected_name if combined else app._selected["name"] + "@run"

        assert table.total == len(names) and table.row_count == table.PAGE_SIZE
        assert "lib-00000.bst@run" in str(table.get_row_at(0)[0 if combined else -1])
        await pilot.press("right_square_bracket", "right_square_bracket")
        await pilot.pause()
        assert table.row_count == 3 and selected() == names[-3] + "@run"
        await pilot.press("up")
        await pilot.pause()
        assert table.result_index == len(names) - 4 and selected() == names[-4] + "@run"
        await pilot.press("j", "down")
        await pilot.pause()
        assert selected() == names[-2] + "@run"
        search = screen.query_one(Input)
        search.value = names[-1].upper()
        await pilot.pause()
        assert table.total == 1 and selected() == names[-1] + "@run"
        search.value = ""
        await pilot.pause()
        assert table.result_index == len(names) - 1 and selected() == names[-1] + "@run"
        await pilot.press("left_square_bracket")
        assert table.offset == table.PAGE_SIZE
        screen.query_one("#sem-target" if combined else "#target", Select).value = old.targets[1]
        await pilot.pause()
        assert table.total == len(names)
        search.value = "not-found"
        await pilot.pause()
        assert table.total == table.row_count == 0
        if not combined:
            search.value = ""
            await pilot.press("e", "right_square_bracket")
            await pilot.pause()
            assert table.total == len(names) and app._selected["to"] == names[table.PAGE_SIZE]

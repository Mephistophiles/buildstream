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
import copy
import sys

import pytest
from textual.widgets import Input, RichLog, Select

from bst_tools.tree.review import main
from bst_tools.tree.review_analysis import ReviewSeries, cache_rows, compare_plans, comparison, plan_rows
from bst_tools.tree.review_cache import CacheScreen
from bst_tools.tree.review_plans import PlanScreen
from bst_tools.tree.review_tui import ReviewApp

from .test_cache_audit import A, B, job, pair
from .test_diff_tui import pair as graphs
from .test_review import detail

TOOL = "tool[1].bst"


def runs(tmp_path):
    old, new = graphs()
    for graph in (old, new):
        graph.cache_state = dict.fromkeys(graph.nodes, "buildable")
    warm = copy.deepcopy(new)
    warm.cache_state = dict.fromkeys(warm.nodes, "cached")
    return [
        pair(tmp_path, 1, old, job(TOOL, key=A[:8])),
        pair(tmp_path, 2, new, job(TOOL, B, action="pull") + job("app.bst", A)),
        pair(tmp_path, 3, warm, ""),
        pair(tmp_path, 4, old, job(TOOL, A, elapsed="00:00:27")),
    ]


def launch(monkeypatch, pairs, *args):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    launched = []
    monkeypatch.setattr(ReviewApp, "run", lambda app: launched.append(app))
    cli = [value for a, b in pairs for value in ("--run", str(a), str(b))]
    assert main(cli + list(args)) == 0
    return launched[0]


@pytest.mark.parametrize("size", [(80, 24), (140, 36)])
async def test_cache_pairs_and_navigation(tmp_path, monkeypatch, size):
    pairs = runs(tmp_path)
    series = ReviewSeries(pairs, None, "run")
    expected = comparison(series, 1, 4, None, TOOL, "keys", True)
    plans = compare_plans(expected.model.graphs, None, {"deps": "run"}, expected.log)
    app = launch(monkeypatch, pairs, "--scope", "run", "--group-by", "cause")
    async with app.run_test(size=size) as pilot:
        await pilot.pause()
        assert isinstance(app.screen, CacheScreen)
        assert app.screen.selected()[:2] == (1, 4)
        assert app.screen.rows == cache_rows(series, "all", "")
        assert app.screen.query_one(RichLog).size.height >= 4
        assert TOOL in detail(app) and "Repeat of #1 (prefix)" in detail(app)
        await pilot.press("r", "/", "t", "o", "o", "l", "escape", "enter")
        await pilot.pause()
        assert len(app.screen_stack) == 1
        assert app.selected_name == TOOL and app.scope == "all"
        assert app.report == expected.report
        assert app.target == expected.target
        assert app.labels[0].startswith("#1 ") and app.labels[1].startswith("#4 ")
        assert app.query_one("#section", Select).value == "keys"
        assert A in detail(app)
        await pilot.press("p")
        await pilot.pause()
        assert isinstance(app.screen, PlanScreen)
        assert app.plans == plans
        assert (app.screen.rows, app.screen.different) == plan_rows(*plans)
        assert app.screen.observed[TOOL]["build_seconds"] == 27
        await pilot.press("escape", "b")
        await pilot.pause()
        assert app.screen.mode == "repeats" and app.screen.query_one(Input).value == "tool"
        await pilot.press("v")
        assert app.screen.selected()[:2] == (3, 4)
        await pilot.press("i")
        await pilot.pause()
        assert app.labels[0].startswith("#3 ") and app.selected_name == TOOL
        assert "CFLAGS" in detail(app)
        await pilot.press("p")
        await pilot.pause()
        assert app.screen.reports[0]["cached"] == ["app.bst"]
        await pilot.press("escape", "b", "escape")
        assert app.selected_name == TOOL


async def test_filters_and_warm_session(tmp_path, monkeypatch):
    app = launch(monkeypatch, runs(tmp_path))
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        await pilot.press("p")
        assert len(app.screen.rows) == 1 and "pull" in detail(app)
        await pilot.press("u")
        assert len(app.screen.rows) == 1 and "mismatch" in detail(app)
        await pilot.press("s", "down", "down")
        assert app.screen.selected() == (2, 3, None)
        assert "0 builds" in detail(app)
        await pilot.press("enter")
        await pilot.pause()
        assert app.build_log["jobs"] == {}
        assert app.labels[1].startswith("#3 ")
        await pilot.press("b")
        assert app.screen.selected() == (2, 3, None)
        await pilot.press("0", "/", "q", "x", "y")
        assert not app.screen.rows and app.is_running
        await pilot.press("escape", "escape")
        assert len(app.screen_stack) == 1


def test_series_validation(tmp_path, monkeypatch):
    pairs = runs(tmp_path)
    app = launch(monkeypatch, pairs, "--days", "1")
    assert len(app.series.runs) == 2
    for args in (
        ["--run", "-", "-"],
        ["--run", *map(str, pairs[0]), "--actual", "log"],
        ["old", "new", "--days", "2"],
        ["only-one-file"],
        [],
    ):
        assert main(args) == 2
    pairs[2][0].write_text("{}")
    with pytest.raises(ValueError, match="changed since audit"):
        app.series.load(1, 2)


async def test_cache_pages_search_and_missing_path(tmp_path, monkeypatch):
    from bst_tools.tree.result_table import ResultTable

    old, _ = graphs()
    messages = "".join(job(f"external-{i:04}.bst") for i in range(425))
    app = launch(monkeypatch, [pair(tmp_path, 1, old, messages)])
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        table = app.screen.query_one(ResultTable)
        assert table.total == 425 and table.row_count == 200
        await pilot.press("right_square_bracket", "down")
        assert app.screen.selected()[2]["element"] == "external-0201.bst"
        await pilot.press("enter")
        await pilot.pause()
        assert isinstance(app.screen, CacheScreen)
        assert app.screen.selected()[2]["element"] == "external-0201.bst"
        await pilot.press("/", "0", "4", "2", "4")
        assert len(app.screen.rows) == 1
        assert "external-0424.bst" in detail(app)


async def test_single_warm_snapshot(tmp_path, monkeypatch):
    old, _ = graphs()
    old.cache_state = dict.fromkeys(old.nodes, "cached")
    app = launch(monkeypatch, [pair(tmp_path, 1, old, "")])
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        assert app.screen.mode == "runs"
        assert app.screen.selected() == (1, 1, None)
        await pilot.press("enter")
        await pilot.pause()
        assert app.old is app.new
        assert app.selected_name == "app.bst"


async def test_series_changes_root_and_reloads_the_right_log(tmp_path, monkeypatch):
    old, new = graphs()
    new.targets = ["mystery.bst"]
    new.edges = {("mystery.bst", TOOL): frozenset(["run"])}
    for g in (old, new):
        g.cache_state = dict.fromkeys(g.nodes, "buildable")
    pairs = [pair(tmp_path, 1, old, job(TOOL, A)), pair(tmp_path, 2, new, job(TOOL, B, action="pull"))]
    app = launch(monkeypatch, pairs)
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        await pilot.press("p", "d")
        await pilot.pause()
        assert app.target == "mystery.bst" and app.selected_name == TOOL
        assert "[run]" in detail(app)
        await pilot.press("p")
        await pilot.pause()
        assert app.screen.observed[TOOL]["outcome"] == "pulled"
        await pilot.press("escape", "b", "0", "enter")
        await pilot.pause()
        assert app.target == "app.bst" and app.selected_name == TOOL
        assert app.labels[0].startswith("#1 ") and app.labels[1].startswith("#1 ")
        assert app.plans is None
        await pilot.press("p")
        await pilot.pause()
        assert app.screen.observed[TOOL]["outcome"] == "matched"


async def test_plan_displays_both_successes_when_last_key_matches(tmp_path):
    from bst_tools.tree.build_log import read_log

    old, new = graphs()
    for graph in (old, new):
        graph.cache_state = dict.fromkeys(graph.nodes, "buildable")
    _, log = pair(tmp_path, 1, new, job(TOOL, A, action="pull") + job(TOOL, B))
    app = ReviewApp(old, new, build_log=read_log(log))
    async with app.run_test(size=(140, 36)) as pilot:
        await pilot.press("p", "/", "t", "o", "o", "l", "escape")
        await pilot.pause()
        assert app.screen.selected() == TOOL
        assert app.screen.cells(0)[2] == "Key mismatch"
        text = " ".join(detail(app).split())
        assert "Multiple successful jobs" in text
        assert f"pull · {A} · mismatch" in text and f"build · {B} · full" in text

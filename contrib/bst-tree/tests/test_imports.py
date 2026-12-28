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
"""Check static imports, including imports inside functions and optional branches."""

import ast
from graphlib import TopologicalSorter
from importlib.util import resolve_name
from pathlib import Path

import pytest

SOURCE = Path(__file__).resolve().parents[1] / "src" / "bst_tree"


def imports(tree, package, modules):
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = resolve_name("." * node.level + (node.module or ""), package)
            # Resolve "from . import plan" without treating "from .model import Graph"
            # as a dependency on a module called bst_tree.model.Graph.
            for alias in node.names:
                child = module + "." + alias.name
                yield child if child in modules else module


@pytest.fixture(scope="module")
def graph():
    paths = {}
    for path in SOURCE.rglob("*.py"):
        parts = path.relative_to(SOURCE.parent).with_suffix("").parts
        name = ".".join(parts[:-1] if path.stem == "__init__" else parts)
        paths[name] = (path, ".".join(parts[:-1]))
    graph = {}
    for name, (path, package) in paths.items():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        graph[name] = set(imports(tree, package, paths))
    return graph


def test_package_is_acyclic(graph):
    # CycleError includes the offending chain. External modules have no outgoing edges.
    assert "bst_tree.plan" in graph
    TopologicalSorter(graph).prepare()


def test_nested_and_absolute_imports():
    code = """
def lookup():
    from . import plan as scheduling
    from .model import Graph
    from bst_tree import provenance
    from bst_tree.traversal import walk
    import bst_tree.adapter as adapter
"""
    modules = {
        "bst_tree.plan",
        "bst_tree.model",
        "bst_tree.provenance",
        "bst_tree.traversal",
        "bst_tree.adapter",
    }
    assert set(imports(ast.parse(code), "bst_tree", modules)) == modules


def dependencies(graph, root):
    seen = set()
    pending = [root]
    while pending:
        for name in graph.get(pending.pop(), ()):
            if name not in seen:
                seen.add(name)
                pending.append(name)
    return seen


@pytest.mark.parametrize(
    "module", ["plan", "plan_validation", "build_timing", "model", "provenance", "impact", "traversal"]
)
def test_analysis_does_not_load_commands_or_executors(graph, module):
    root = "bst_tree." + module
    assert root in graph
    forbidden = {
        "argparse",
        "subprocess",
        "buildstream",
        "bst_tools_core.cli",
        "bst_tools_core.process",
        "bst_tools_core.project",
        "bst_tools_core.ui",
        "rich",
        "textual",
        "bst_tree.adapter",
        "bst_tree.cli_common",
        "bst_tree.plan_render",
        "bst_tree.trace_backend",
    }
    for name in dependencies(graph, root):
        assert name not in forbidden and name.split(".")[0] not in forbidden, (root, name)
        assert not name.endswith(("_cli", "_tui")), (root, name)


def test_graph_operations_do_not_pull_in_other_features(graph):
    assert "bst_tree.lint" not in dependencies(graph, "bst_tree.optimize")
    assert "bst_tree.semantic" not in dependencies(graph, "bst_tree.impact")
    assert "bst_tree.model" not in dependencies(graph, "bst_tree.provenance")

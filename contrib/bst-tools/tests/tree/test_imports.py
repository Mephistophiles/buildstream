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
from graphlib import CycleError, TopologicalSorter
from importlib.util import resolve_name
from pathlib import Path

import pytest

SOURCE = Path(__file__).resolve().parents[2] / "src"


def imports(tree, package, modules):
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = resolve_name("." * node.level + (node.module or ""), package)
            # Resolve "from . import plan" without treating "from .model import Graph"
            # as a dependency on a module called bst_tools.tree.model.Graph.
            for alias in node.names:
                child = module + "." + alias.name
                yield child if child in modules else module


@pytest.fixture(scope="module")
def graph():
    paths = {}
    for path in SOURCE.rglob("*.py"):
        parts = path.relative_to(SOURCE).with_suffix("").parts
        name = ".".join(parts[:-1] if path.stem == "__init__" else parts)
        paths[name] = (path, ".".join(parts[:-1]))
    graph = {}
    for name, (path, package) in paths.items():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        graph[name] = set(imports(tree, package, paths))
    return graph


def test_package_is_acyclic(graph):
    # CycleError includes the offending chain. External modules have no outgoing edges.
    assert {"bst_tree.api", "bst_tools.artifacts", "bst_tools.cas.batch", "bst_tools.cas.index"} <= graph.keys()
    assert "bst_tools.cas.batch" in graph["bst_tools.cas.index"]
    assert "bst_tools.cas.digest" in graph["bst_tools.cas.batch"]
    TopologicalSorter(graph).prepare()


def test_cycle_guard_detects_the_old_lazy_cas_cycle(graph):
    # Reintroduce just the old import in memory, leaving the fixture unchanged.
    batch = "bst_tools.cas.batch"
    with pytest.raises(CycleError):
        TopologicalSorter({**graph, batch: graph[batch] | {"bst_tools.cas.index"}}).prepare()


def test_nested_and_absolute_imports():
    code = """
def lookup():
    from . import plan as scheduling
    from .model import Graph
    from bst_tools.tree import provenance
    from bst_tools.tree.traversal import walk
    import bst_tools.tree.adapter as adapter
"""
    modules = {
        "bst_tools.tree.plan",
        "bst_tools.tree.model",
        "bst_tools.tree.provenance",
        "bst_tools.tree.traversal",
        "bst_tools.tree.adapter",
    }
    assert set(imports(ast.parse(code), "bst_tools.tree", modules)) == modules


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
    "module",
    [
        "plan",
        "plan_validation",
        "build_timing",
        "model",
        "provenance",
        "impact",
        "traversal",
        "lint_checks",
        "optimization",
        "graph_query",
        "saved_query",
        "graph_why",
        "cache_analysis",
        "review_analysis",
        "release",
        "release_scope",
        "release_search",
        "release_variant",
        "release_compare",
        "release_metadata",
        "release_review",
        "assembly",
        "sbom_report",
    ],
)
def test_analysis_does_not_load_commands_or_executors(graph, module):
    root = "bst_tools.tree." + module
    assert root in graph
    forbidden = {
        "argparse",
        "subprocess",
        "buildstream",
        "sqlite3",
        "bst_tools.artifacts",
        "socket",
        "requests",
        "http",
        "urllib",
        "httpx",
        "aiohttp",
        "grpc",
        "bst_tools.core.cli",
        "bst_tools.core.process",
        "bst_tools.core.project",
        "bst_tools.core.ui",
        "rich",
        "textual",
        "bst_tools.tree.adapter",
        "bst_tools.tree.cli_common",
        "bst_tools.tree.plan_render",
        "bst_tools.tree.trace_backend",
    }
    for name in dependencies(graph, root):
        assert name not in forbidden and name.split(".")[0] not in forbidden, (root, name)
        assert name != "bst_tools.cas" and not name.startswith("bst_tools.cas."), (root, name)
        assert not name.endswith(("_cli", "_tui", "_render")), (root, name)


def test_graph_operations_do_not_pull_in_other_features(graph):
    assert "bst_tools.tree.lint_checks" not in dependencies(graph, "bst_tools.tree.optimization")
    assert "bst_tools.tree.semantic" not in dependencies(graph, "bst_tools.tree.impact")
    assert "bst_tools.tree.model" not in dependencies(graph, "bst_tools.tree.provenance")


def test_public_api_imports_analysis_without_frontends(graph):
    names = dependencies(graph, "bst_tree.api")
    assert "bst_tools.tree.api" in names
    assert {"argparse", "textual", "rich", "bst_tools.core.cli", "bst_tools.tree.cli_common"}.isdisjoint(names)
    assert not any(name.endswith(("_cli", "_tui", "_render")) for name in names)


def test_batch_digest_parser_has_no_index_dependency(graph):
    assert "bst_tools.cas.index" not in dependencies(graph, "bst_tools.cas.batch")
    for name in dependencies(graph, "bst_tools.cas.digest"):
        assert not name.startswith(("bst_tools.cas.", "google.protobuf", "sqlite3")), name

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
import pytest
from test_core import graph

from bst_tree.cli import main
from bst_tree.diff_cli import closure_main, graph_main
from bst_tree.headless import main_chains, main_path, main_paths, main_rdeps, main_rebuild
from bst_tree.model import write_snapshot


@pytest.mark.parametrize("semantic", [False, True])
@pytest.mark.parametrize("output", ["json", "text"])
def test_diff_with_input_history(semantic, output, capsys, tmp_path):
    a, b = tmp_path / "old.json", tmp_path / "new.json"
    g = graph()
    write_snapshot(g, a)
    g.nodes["compiler.bst"]["key"] = "updated"
    del g.edges["app.bst", "compiler.bst"]
    write_snapshot(g, b)
    args = [str(a), str(b), "--explain", "--history", "--ignore-fields", "kind", "--check"]
    if semantic:
        args += ["--scope", "build", "--target", "app.bst"]
    if output == "json":
        args += ["--format", "json"]
    assert main(["diff", *args]) == 1
    expected = capsys.readouterr()
    assert (closure_main if semantic else graph_main)(args) == 1
    assert capsys.readouterr() == expected


@pytest.mark.parametrize(
    "name,command,arguments",
    [
        ("path", main_path, ["app.bst", "sub:lib.bst"]),
        ("paths", main_paths, ["sub:lib.bst"]),
        ("chains", main_chains, ["app.bst", "sub:lib.bst"]),
        ("rdeps", main_rdeps, ["sub:lib.bst"]),
        ("rebuild", main_rebuild, ["app.bst", "sub:lib.bst"]),
    ],
)
@pytest.mark.parametrize("output", [[], ["--format", "json"]])
def test_migrate_v1_queries(name, command, arguments, output, tmp_path, capsys):
    snapshot = tmp_path / "graph.json"
    write_snapshot(graph(), snapshot)
    args = [*arguments, "--snapshot", str(snapshot), *output]
    assert main([name, *args]) == 0
    expected = capsys.readouterr()
    assert command(args) == 0
    assert capsys.readouterr() == expected

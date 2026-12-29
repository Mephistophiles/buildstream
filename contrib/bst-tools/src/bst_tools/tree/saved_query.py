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
"""Persist only graph query inputs. Replay always needs explicit declarations."""

from dataclasses import replace

from bst_tools.core.json_input import read_json

from .graph_query import QUERIES, query_graph
from .model import write_json
from .traversal import SCOPES

_BASE = {"format_version", "kind", "query", "requested_targets", "scope"}
_PARAMETERS = {
    "tree": {"match"},
    "rdeps": {"element", "direct"},
    "paths": {"element"},
    "path": {"source", "element"},
    "chains": {"source", "element", "max_chains"},
    "rebuild": {"source", "element"},
}


def _validate(data):
    if (
        not isinstance(data, dict)
        or data.get("kind") != "graph-query"
        or type(data.get("format_version")) is not int
        or data["format_version"] != 1
        or data.get("query") not in QUERIES
        or data.get("scope") not in SCOPES
    ):
        raise ValueError("Expected a version 1 graph-query with a valid command and scope")
    fields = _BASE | _PARAMETERS[data["query"]]
    if set(data) - fields or fields - {"match"} - data.keys():
        raise ValueError("Unexpected or missing graph query fields")
    roots = data["requested_targets"]
    if (
        not isinstance(roots, list)
        or not roots
        or not all(isinstance(root, str) and root for root in roots)
        or len(set(roots)) != len(roots)
    ):
        raise ValueError("Expected unique graph query targets")
    for key in ("source", "element"):
        if key in data and (not isinstance(data[key], str) or not data[key]):
            raise ValueError(f"Expected a graph query {key} name")
    if "source" in data and roots != [data["source"]]:
        raise ValueError("Graph query targets must agree with source")
    if "match" in data and not isinstance(data["match"], str):
        raise ValueError("Expected a string for match")
    if "direct" in data and type(data["direct"]) is not bool:
        raise ValueError("Expected a boolean for direct")
    if "max_chains" in data and (type(data["max_chains"]) is not int or data["max_chains"] < 1):
        raise ValueError("Expected a positive integer for max_chains")


def write_query(report, path):
    """Save a request from a query_graph result, excluding graph data and answers."""
    if str(path) == "-":
        raise ValueError("A saved query requires a separate file")
    if not isinstance(report, dict) or report.get("query") not in QUERIES:
        raise ValueError("Expected a graph query report")
    fields = _BASE | _PARAMETERS[report["query"]]
    data = {key: report[key] for key in fields if key in report}
    data["kind"] = "graph-query"
    _validate(data)
    write_json(data, path)


def replay_query(graph, path, *, command=None):
    """Run the saved request against a full graph, optionally checking the command."""
    if graph.scope != "all":
        raise ValueError("Replaying a query requires an unscoped graph")
    if str(path) == "-":
        raise ValueError("A saved query requires a separate file")
    data = read_json(path)
    _validate(data)
    query = data["query"]
    if command is not None and command != query:
        raise ValueError(f"Saved query is for {query}, expected {command}")
    roots = data["requested_targets"]
    for root in roots:
        if root not in graph.nodes:
            raise ValueError(f"Saved target is absent from the loaded graph: {root}")
    options = {key: data[key] for key in _PARAMETERS[query] if key in data}
    return query_graph(replace(graph, targets=roots), query, scope=data["scope"], **options)

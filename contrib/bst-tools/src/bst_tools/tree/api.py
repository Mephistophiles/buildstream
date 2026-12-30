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
"""Supported Python interface for headless consumers. See API.md for the versioning policy."""

import json
from importlib.resources import files

from .adapter import capture
from .build_history import estimate, read_history
from .build_timing import analyze_runs
from .cache_analysis import audit
from .diff import compare, has_changes
from .explain import analyze as explain_keys
from .graph_query import query_graph
from .graph_why import explain_why
from .impact import compare_impact, consumers, has_impact, removal_impact, simulate
from .lint_checks import check as lint
from .lint_checks import policy
from .lint_metrics import read_sizes
from .model import Graph, read_snapshot, write_snapshot
from .optimization import optimize
from .output_contracts import output_contracts, output_schema, validate_stream
from .plan import plan
from .release_review import ReleaseInputs
from .release_review import compare_releases as _compare_releases
from .saved_query import replay_query, write_query
from .semantic import SemanticDiff, has_semantic_changes
from .trends import trends

API_VERSION = 1

__all__ = (
    "API_VERSION",
    "Graph",
    "ReleaseInputs",
    "SemanticDiff",
    "analyze_runs",
    "audit",
    "capture",
    "compare",
    "compare_impact",
    "compare_releases",
    "consumers",
    "estimate",
    "explain_keys",
    "explain_why",
    "has_changes",
    "has_impact",
    "has_semantic_changes",
    "lint",
    "optimize",
    "output_contracts",
    "plan",
    "policy",
    "query_graph",
    "read_history",
    "read_sizes",
    "read_snapshot",
    "removal_impact",
    "replay_query",
    "report_schema",
    "simulate",
    "trends",
    "validate_stream",
    "write_query",
    "write_snapshot",
)


def compare_releases(before: ReleaseInputs, after: ReleaseInputs, *, index=None, **options):
    """Compare two release scopes, optionally caching both inventories in a local database."""
    if "cas_variant" in options:
        from .release_binding import bind_variant

        options["cas_variant"] = bind_variant(options["cas_variant"], options.get("timeout"))
    if index is None:
        return _compare_releases(before, after, **options)
    from .sbom_index import open_index

    roots = [directory for inputs in (before, after) for _, directory in inputs.bundles]
    with open_index(index, "release", roots=roots) as cache:
        return _compare_releases(before, after, index=cache, **options)


def report_schema(command: str, version: int = 1, *, mode=None, framing="json") -> dict:
    """Return a standalone JSON Schema for one executable and format_version.

    Every call returns an independent document with local references only.
    Consumers select a trusted command name and an explicitly supported version.
    """
    if not isinstance(command, str) or type(version) is not int:
        raise ValueError("Expected a command name and integer report version")
    if mode is not None or framing != "json" or command in ("bst-cas", "bst-diff", "bst-elf"):
        return output_schema(command, version, mode, framing)
    schema = json.loads(files(__package__).joinpath("report-schemas.json").read_text(encoding="utf-8"))
    ref = {"$ref": f"#/$defs/{command}-v{version}"}
    if ref not in schema.pop("anyOf"):
        raise ValueError(f"Unsupported report schema for {command} version {version}")
    return {**schema, **ref}

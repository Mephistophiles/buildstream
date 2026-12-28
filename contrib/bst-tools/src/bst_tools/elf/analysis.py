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
"""ELF dependency reports for an existing inventory, without CLI or project access."""

from bst_tools.core.paths import normalize_path as path_name
from .resolve import Resolver, load_profile

MAX_ELF_SIZE = 512 * 1024 * 1024
MAX_CONTEXTS = 10000


def inspector():
    try:
        from .archive import inspect
    except ImportError as error:
        raise ValueError("ELF analysis requires pyelftools. Install bst-tools[elf]") from error
    return inspect


def audit(entries, coverage, profile, *, roots=(), expect_machine=None, max_contexts=MAX_CONTEXTS):
    """Build the same v1 report for project, saved and in-memory inventories."""
    try:
        contexts, findings, errors = Resolver(entries, profile).audit(
            [path_name(p) for p in roots], expect_machine, max_contexts
        )
    except ValueError as error:
        contexts, findings, errors = [], [], [{"message": str(error)}]
    coverage = {**coverage, "errors": [*coverage["errors"], *errors], "complete": coverage["complete"] and not errors}
    return {
        "format_version": 1,
        "query": "elf-dependencies",
        "profile": profile,
        "files": sorted([e for e in entries if "elf" in e], key=lambda e: e["id"]),
        "contexts": contexts,
        "findings": findings,
        "coverage": coverage,
        "limitations": [
            "Declared DT_NEEDED/interpreter analysis only; no target code executed.",
            "No host library lookup, ld.so.cache, hwcaps, LD_PRELOAD, secure-execution simulation, dlopen or symbol binding.",
            "Artifact overlaps remain ambiguous; no staging winner or post-integration filesystem is inferred.",
        ],
    }


def analyze_image(artifact, *, profile=None, roots=(), max_elf_size=MAX_ELF_SIZE, max_contexts=MAX_CONTEXTS):
    """Inspect one already scanned image without another tar inventory or JSON round trip."""
    entries, errors = inspector()(artifact, max_elf_size=max_elf_size)
    coverage = {
        "selected": 1,
        "inspected": 1,
        "skipped": [],
        "missing": [],
        "errors": errors,
        "complete": not errors,
        "may_fetch": artifact.provider.may_fetch,
    }
    return audit(
        entries, coverage, profile if profile is not None else load_profile(), roots=roots, max_contexts=max_contexts
    )

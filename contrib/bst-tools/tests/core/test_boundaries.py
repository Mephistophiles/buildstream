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
"""Check the real suite source tree, including lazy and relative imports."""

import ast
from importlib.util import resolve_name
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[2] / "src/bst_tools"


# Only these headless library interfaces cross application boundaries.
SERVICES = {
    "tree/sbom.py": {"bst_tools.elf.analysis.analyze_image"},
    "tree/sbom_inventory_cli.py": {
        "bst_tools.elf.analysis.MAX_CONTEXTS",
        "bst_tools.elf.analysis.MAX_ELF_SIZE",
        "bst_tools.elf.analysis.load_profile",
    },
    "tree/review_files.py": {"bst_tools.diff.artifacts.ArtifactComparison"},
}

# The optional CAS implementation may only be imported at the point of use.
LAZY_SERVICES = {
    "artifacts.py": {
        "bst_tools.cas.config.cas_directory",
        "bst_tools.cas.index.Index",
        "bst_tools.cas.digest.digest_parts",
        "bst_tools.cas.batch.load_artifacts",
    },
    "grep/cli.py": {"bst_tools.cas.cache.index_cache", "bst_tools.cas.cache.source_owners"},
    "tree/doctor.py": {"bst_tools.cas.config.cas_directory"},
    "tree/release_binding.py": {"bst_tools.cas.observation.variant_roots"},
    "tree/cache_pressure.py": {"bst_tools.cas.turnover.pressure_evidence"},
    "tree/review_bindings.py": {"bst_tools.cas.index.digest_parts"},
}


# Only the compatibility router can reach these parser and handler pairs.
ALIAS_TARGETS = {
    f"bst_tools.{tool}.cli.{entry}" for tool in ("blame", "elf", "grep") for entry in ("parser", "execute")
}


def test_application_packages_only_import_declared_services():
    domains = {"tree", "diff", "elf", "blame", "grep", "cas", "core"}
    for domain in domains | {"artifacts"}:
        paths = list((SOURCE / domain).rglob("*.py"))
        if domain == "artifacts":
            paths = [SOURCE / "artifacts.py"]
        else:
            assert len(paths) > 1, domain
        allowed = {domain, "core"}
        for path in paths:
            permitted = allowed.copy()
            if domain != "core" and (domain != "cas" or path.name == "cli.py"):
                permitted.add("artifacts")
            package = ".".join(path.parent.relative_to(SOURCE.parent).parts)
            tree = ast.parse(path.read_text(encoding="utf-8"))
            relative = path.relative_to(SOURCE).as_posix()
            lazy = {
                node
                for function in ast.walk(tree)
                if isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef))
                for statement in function.body
                for node in ast.walk(statement)
                if isinstance(node, (ast.Import, ast.ImportFrom))
            }
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom):
                    prefix = resolve_name("." * node.level + (node.module or ""), package)
                    names = [prefix + "." + a.name for a in node.names]
                else:
                    continue
                for name in names:
                    root, _, rest = name.partition(".")
                    assert root != "bst_tree", (path, name)
                    if root == "bst_tools" and rest:
                        if name in SERVICES.get(relative, ()):
                            continue
                        if name in LAZY_SERVICES.get(relative, ()) or (
                            relative == "cas/aliases.py" and name in ALIAS_TARGETS
                        ):
                            assert node in lazy, (path, name)
                            continue
                        assert rest.split(".")[0] in permitted, (path, name)


def test_removed_implementation_copies_are_not_shims():
    for domain in ("elf", "blame", "grep"):
        for name in ("project.py", "process.py"):
            assert not (SOURCE / domain / name).exists()
    for name in ("artifacts.py", "artifact_cli.py", "artifact_tui.py", "artifact_process.py"):
        assert not (SOURCE / "tree" / name).exists()

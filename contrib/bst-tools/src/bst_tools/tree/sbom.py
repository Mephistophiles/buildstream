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
"""Scan one image and optionally audit ELF inputs before constructing a native report."""

import re

from bst_tools.artifacts import Artifact
from bst_tools.core.json_input import Budget, document
from bst_tools.core.paths import normalize_path
from bst_tools.elf.analysis import analyze_image

from .sbom_report import build_report, elf_evidence, inventory, inventory_digest

__all__ = ("analyze", "inventory", "inventory_digest")


def analyze(
    image,
    *,
    elf=None,
    elf_options=None,
    elf_owner="image.bst",
    links=(),
    archives=(),
    lto=(),
    scripts=(),
    transforms=(),
    provider=None,
    filename=None,
    trace=None,
    consumer=None,
    include_sha1=False,
    budget=None,
):
    if (trace is not None) != bool(consumer) or (trace is not None and len(links) != 1):
        raise ValueError("Trace witnesses require --trace, --consumer and exactly one --link")
    if provider is not None and (not re.fullmatch("[0-9a-f]{64}", provider) or filename is not None):
        raise ValueError("Supply one lowercase SHA-256 digest or one image path")
    if filename is not None:
        filename = normalize_path(filename)
    if elf is not None and elf_options is not None:
        raise ValueError("Choose either --analyze-elf or --elf")
    budget = budget or Budget()
    artifact = Artifact.from_archive(image, elf_owner, include_sha1=include_sha1)
    files = inventory(artifact)
    requirements, roots, profile, coverage = [], set(), None, None
    if elf is not None or elf_options is not None:
        try:
            data = document(elf, budget) if elf is not None else analyze_image(artifact, **elf_options)
            requirements, roots, profile, coverage = elf_evidence(files, data)
        except (KeyError, TypeError, IndexError, RecursionError) as exc:
            raise ValueError("Malformed bst-elf evidence") from exc
    del artifact  # Release tar member offsets before loading link maps and traces.
    return build_report(
        files,
        requirements=requirements,
        roots=roots,
        profile=profile,
        coverage=coverage,
        links=links,
        archives=archives,
        lto=lto,
        scripts=scripts,
        transforms=transforms,
        provider=provider,
        filename=filename,
        trace=trace,
        consumer=consumer,
        budget=budget,
    )

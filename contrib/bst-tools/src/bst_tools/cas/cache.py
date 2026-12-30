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
"""Index files trees referenced by local BuildStream 2 artifact metadata."""

from contextlib import contextmanager
from pathlib import Path

from google.protobuf.message import DecodeError

from bst_tools.core.cancellation import Cancelled

from .digest import digest_parts
from .index import database_errors
from .presence import presence_scan
from .reapi import Artifact, Source
from .ref_scan import checked_refs, read_metadata

MAX_ERRORS = 64


@database_errors
def index_cache(
    index, refs_directory=None, progress=None, *, sources=False, on_tree=None, seen=None, on_metadata=None
):
    with scan_cache(
        index, refs_directory, progress, sources=sources, on_tree=on_tree, seen=seen, on_metadata=on_metadata
    ) as result:
        return result


@contextmanager
def scan_cache(
    index,
    refs_directory=None,
    progress=None,
    *,
    sources=False,
    on_tree=None,
    seen=None,
    on_metadata=None,
    on_missing=None,
):
    """Finalize completeness on context exit, after any consumer-side aggregation."""
    refs = Path(refs_directory) if refs_directory else index.cas_directory.parent / "artifacts" / "refs"
    result = {
        "cas_directory": str(index.cas_directory),
        "refs_directory": str(refs),
        "index_path": str(index.database),
        "refs": 0,
        "indexed_trees": 0,
        "reused_refs": 0,
        "without_files": 0,
        "errors": [],
        "complete": False,
    }
    seen = set() if seen is None else seen

    omitted = 0

    def error(path, message):
        nonlocal omitted
        if len(result["errors"]) < MAX_ERRORS:
            result["errors"].append({"ref": str(path)[:1024], "message": str(message)[:1024]})
        else:
            omitted += 1

    # Callers can share output deduplication across roots, never presence evidence.
    observed = {}
    with presence_scan(index) as presence, checked_refs(index, refs, error) as records:
        for ref, parent, name, info in records:
            result["refs"] += 1
            try:
                data = read_metadata(parent, name, info)
                artifact = (Source if sources else Artifact).FromString(data)
                if artifact.version not in ((0,) if sources else (2,)):
                    raise ValueError(f"Unsupported artifact metadata version: {artifact.version}")
                if on_metadata is not None:
                    on_metadata(ref, artifact)
                    continue
                if not artifact.HasField("files"):
                    if sources:
                        raise ValueError("Source metadata has no files tree")
                    result["without_files"] += 1
                    continue
                digest = f"{artifact.files.hash}/{artifact.files.size_bytes}"
                digest_parts(digest)
                if digest not in observed:
                    entries = index.tree(digest)
                    if digest not in seen and on_tree:
                        on_tree(str(refs / ref), digest, entries)
                    observed[digest] = []
                if digest in seen:
                    result["reused_refs"] += 1
                else:
                    seen.add(digest)
                    result["indexed_trees"] += 1
                observed[digest].append(ref)
            except (BrokenPipeError, Cancelled):
                raise
            except (OSError, ValueError, DecodeError) as exception:
                error(ref, exception)
            finally:
                if progress:
                    progress(result)
        yield result
    if presence.failed:
        seen.difference_update(presence.failed)
        if on_missing:
            on_missing(presence.failed, error)
        for digest, message in presence.failed.items():
            for ref in observed.get(digest, ()):
                index.check()
                error(ref, message)
    result["stats"] = index.stats()
    if omitted:
        result["errors"].append({"ref": ".", "message": f"{omitted} additional diagnostics omitted"})
    result["complete"] = not result["errors"]


def source_owners(index):
    """Map exact saved source digests to historical project/normalized-element IDs."""
    refs = index.cas_directory.parent / "artifacts" / "refs"
    owners = {}
    if not refs.exists() and not refs.is_symlink():
        return owners, []

    def record(ref, artifact):
        parts = Path(ref).parts
        if len(parts) != 3:
            raise ValueError("Expected project/element/key artifact reference")
        if not artifact.HasField("sources"):
            return
        digest = f"{artifact.sources.hash}/{artifact.sources.size_bytes}"
        digest_parts(digest)
        owner = "/".join(parts[:2])
        owners.setdefault(digest, {}).setdefault(owner, set()).add(ref)

    report = index_cache(index, refs, on_metadata=record)
    return {
        digest: [
            {"element": owner, "artifact_refs": sorted(references)} for owner, references in sorted(values.items())
        ]
        for digest, values in owners.items()
    }, report["errors"]

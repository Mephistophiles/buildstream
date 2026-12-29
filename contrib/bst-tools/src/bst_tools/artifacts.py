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
"""Common artifact inventories. Only an explicit checkout may retrieve data."""

import os
import tarfile
import tempfile
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from pathlib import Path
from threading import Event

from .core.archive import (
    FILE_KINDS,
    Archive,
    FileContent,
    archive_name,
    check_cancelled,
)
from .core.paths import normalize_path
from .core.process import Cancelled, CommandRunner, child, diagnostic_text


@dataclass(frozen=True)
class Provider:
    source: str
    element: str | None = None
    key: str | None = None
    tree: str | None = None

    @property
    def may_fetch(self):
        return self.source == "checkout"


@dataclass(frozen=True)
class ReadResult:
    name: str
    artifact: "Artifact | None" = None
    error: str | None = None

    def require(self):
        if self.error is not None:
            raise ValueError(f"{self.name}: {self.error}")
        return self.artifact


def open_cas(directory=None, database=None, *, cancelled=None, serialized_workers=False):
    """Discover the local cache only when requested. The index is external to it."""
    from .cas.config import cas_directory

    try:
        from .cas.index import Index
    except ImportError as error:
        raise ValueError("CAS mode requires protobuf. Install bst-tools[cas]") from error
    return Index(cas_directory(directory), database, cancelled=cancelled, serialized_workers=serialized_workers)


def cas_arguments(parser):
    parser.add_argument("--cas", action="store_true", help="Use local CAS only, discovering its path if needed")
    parser.add_argument("--cas-directory", help="Local CAS directory (also enables CAS mode, or BST_CAS_DIRECTORY)")
    parser.add_argument("--cas-index", help="Derived SQLite index outside the CAS (or BST_CAS_INDEX)")


def cas_options(args, *, required=False, offline=False):
    explicit = args.cas or args.cas_directory is not None
    if offline and (explicit or args.cas_index):
        raise ValueError("Archive inputs cannot be combined with CAS options")
    if not offline and (explicit or required or os.environ.get("BST_CAS_DIRECTORY")):
        return {"directory": args.cas_directory, "database": args.cas_index}
    if args.cas_index:
        raise ValueError("--cas-index requires --cas, --cas-directory or BST_CAS_DIRECTORY")
    return None


def cas_context(args, **kwargs):
    options = cas_options(args, **kwargs)
    return open_cas(**options) if options else nullcontext(None)


def archive_inputs(pairs):
    archives = dict(pairs)
    if len(archives) != len(pairs) or any(not name for name in archives):
        raise ValueError("Duplicate or empty archive owner")
    return archives


def select(graph):
    """Select current artifact providers independently of historical index hits."""
    keys, missing, skipped = {}, [], []
    for name in sorted(graph.selected):
        node = graph.nodes[name]
        if node["kind"] in ("junction", "stack"):
            skipped.append(name)
        elif node["state"] in ("cached", "failed"):
            keys[name] = node["full-key"]
        else:
            missing.append((name, node["state"]))
    return keys, missing, skipped


class Artifact(FileContent):
    """A snapshot of one provider. Names are relative, paths in listings are rooted."""

    def __init__(self, provider, entries, *, archive=None, index=None, cancelled=None):
        self.provider = provider
        self.entries = entries
        self.archive = archive
        self.index = index
        self.cancelled = cancelled or Event()
        self.written = {}

    @classmethod
    def from_archive(cls, path, owner=None, *, cancelled=None, include_sha1=False):
        archive = Archive(path, cancelled or Event()).scan(include_sha1=include_sha1)
        return cls(Provider("archive", owner), archive.entries, archive=archive, cancelled=archive.cancelled)

    @classmethod
    def from_tree(cls, index, digest):
        """Open an exact files-tree digest without inferring any current owner."""
        return cls.from_indexed_tree(index, digest, index.tree(digest))

    @classmethod
    def from_indexed_tree(cls, index, digest, rows):
        """Adapt rows just validated by index_cache without a second full tree walk."""
        return cls._from_cas(index, Provider("cas", tree=digest), rows)

    @classmethod
    def _from_cas(cls, index, provider, rows):
        from .cas.digest import digest_parts

        entries = {}
        for row in rows:
            index.check()
            path = row["path"]
            name = archive_name(path[1:])
            if not name or path != "/" + name or name in entries:
                raise ValueError(f"Invalid or duplicate CAS path: {path!r}")
            kind = row["kind"]
            entry = {"type": kind}
            if kind == "file":
                sha, size = digest_parts(row["digest"])
                if size != row["size"]:
                    raise ValueError(f"Inconsistent CAS size for {path}")
                entry.update(size=size, sha256=sha, executable=row["executable"])
            elif kind == "symlink":
                entry["target"] = row["link_target"]
            elif kind == "directory":
                entry["digest"] = row["digest"]
            else:
                raise ValueError(f"Invalid CAS entry type: {kind}")
            entries[name] = entry
        return cls(provider, entries, index=index, cancelled=index.cancelled)

    def check(self):
        check_cancelled(self.cancelled)
        if self.archive is not None:
            self.archive.check()
        else:
            self.index.check()

    def digest(self, name):
        entry = self.entries[name]
        if entry["type"] not in FILE_KINDS:
            raise ValueError("Only regular files and resolved hardlinks can be read")
        return f"{entry['sha256']}/{entry['size']}"

    def listing(self):
        """Yield metadata in the same form as bst artifact list-contents."""
        for name, info in self.entries.items():
            kind = info["type"]
            row = {
                "path": normalize_path(name),
                "kind": kind,
                "size": info.get("size", len(info.get("target", ""))),
                "executable": info.get(
                    "executable", bool(info.get("mode", 0) & 0o111) if kind in FILE_KINDS else False
                ),
                "link_target": info.get("target"),
            }
            if kind in FILE_KINDS:
                row["digest"] = self.digest(name)
            elif "digest" in info:
                row["digest"] = info["digest"]
            yield row

    @contextmanager
    def stream(self, name):
        self.check()
        if name not in self.entries:
            raise ValueError(f"Unknown artifact member: {name}")
        digest = self.digest(name)
        source = self.archive.stream(name) if self.archive is not None else self.index.blob(digest)
        with source as stream:
            yield stream
        self.check()

    def has_elf_header(self, name):
        if self.index is None:
            return self.entries[name]["elf"]
        # A header probe is not a verified content read or a reusable analysis.
        with self.index._open(self.digest(name)) as stream:
            return stream.read(4) == b"\x7fELF"

    def analyze(self, name, namespace, analyzer):
        self.check()
        if self.index is not None:
            return self.index.analyze(self.digest(name), namespace, analyzer)
        with self.stream(name) as stream:
            return analyzer(stream)

    @contextmanager
    def files(self):
        """Private regular files for external readers. Never expose a CAS inode or follow a target link."""
        with tempfile.TemporaryDirectory(prefix="bst-search-") as directory:
            root = Path(directory)
            for name, info in self.entries.items():
                if info["type"] in FILE_KINDS:
                    self.materialize(name, root)
            origin = "cas:" + self.provider.tree if self.index is not None else self.provider.source
            yield root, origin


@contextmanager
def preview_member(path, name):
    """Bounded viewer path: require one regular member without hashing the entire export."""
    with tarfile.open(path, "r:") as bundle:
        matches = [item for item in bundle if archive_name(item.name) == name]
        if not matches:
            raise ValueError(f"File is no longer in the artifact: {name}")
        if len(matches) != 1:
            raise ValueError(f"Duplicate archive path: {name}")
        if not matches[0].isfile():
            raise ValueError("Only regular files can be previewed; links are not followed")
        with bundle.extractfile(matches[0]) as stream:
            yield stream


@contextmanager
def checkout_stream(project, name, expected_key):
    """Stream a selected-file comparison without retaining an entire live export."""
    with child(project.checkout_command(name), binary=True) as (process, diagnostics):
        yield process.stdout
        # Drain padding past the tar end marker before waiting on a pipe writer.
        while process.stdout.read(64 * 1024):
            pass
        process.wait()
        if process.returncode:
            raise ValueError(diagnostic_text(diagnostics) or f"bst checkout exited {process.returncode}")
    records = project.report([name], ("full-key",))
    if len(records) != 1 or records[0]["full-key"].strip() != expected_key:
        raise ValueError("Artifact key changed while comparing; retry")


def checkout(
    project,
    name,
    path,
    runner,
    *,
    timeout=120,
    limit=1024 * 1024,
    expected_key=None,
    check_identity=True,
    cancelled=None,
):
    """Explicit live export. A ref accepted by artifact checkout need not be a project element."""

    def identity():
        rows = project.report([name], ("full-key", "artifact-cas-digest"))
        if len(rows) != 1:
            raise ValueError("Artifact disappeared before export")
        key = rows[0]["full-key"].strip()
        if expected_key is not None and key != expected_key:
            raise ValueError("Project key changed during export; retry")
        return Provider("checkout", name, key, rows[0]["artifact-cas-digest"].strip() or None)

    if cancelled is not None:
        check_cancelled(cancelled)
    before = identity() if check_identity else Provider("checkout", name)
    with path.open("xb") as output:
        result = runner(project.checkout_command(name), timeout=timeout, limit=limit, stdout_file=output)
    if result.returncode or result.timed_out or result.truncated:
        raise ValueError(result.stderr.strip() or "Artifact checkout failed, timed out or diagnostics exceeded limit")
    after = identity() if check_identity else before
    # A successful fetch can populate an initially unknown tree for the same key.
    if before.key != after.key or (before.tree and before.tree != after.tree):
        raise ValueError("Artifact identity changed during export; retry")
    archive = Archive(path, cancelled or Event()).scan()
    return Artifact(after, archive.entries, archive=archive, cancelled=archive.cancelled)


def read_many(
    keys,
    *,
    project=None,
    index=None,
    archives=None,
    export=False,
    runner=None,
    timeout=120,
    limit=1024 * 1024,
    cancelled=None,
):
    """Yield per-owner results from exactly one source. Consume live files before advancing."""
    if sum((index is not None, archives is not None, export)) != 1:
        raise ValueError("Select exactly one of local CAS, saved archives or explicit checkout")
    if archives is None and project is None:
        raise ValueError("Project required to resolve current owners")
    if cancelled is not None:
        check_cancelled(cancelled)
    if index is not None:
        from .cas.batch import load_artifacts

        for name, rows, identity, error in load_artifacts(index, project, keys, keys):
            if error:
                yield ReadResult(name, error=error)
                continue
            provider = Provider("cas", name, identity["full-key"], identity["artifact-cas-digest"])
            try:
                artifact = Artifact._from_cas(index, provider, rows)
            except Cancelled:
                raise
            except ValueError as exc:
                yield ReadResult(name, error=str(exc))
                continue
            yield ReadResult(name, artifact)
        return

    if export and runner is None:
        runner = CommandRunner(cancelled)
    for name in sorted(keys):
        with tempfile.TemporaryDirectory(prefix="bst-export-") if export else nullcontext() as root:
            try:
                if export:
                    artifact = checkout(
                        project,
                        name,
                        Path(root) / "files.tar",
                        runner,
                        timeout=timeout,
                        limit=limit,
                        expected_key=keys[name],
                        cancelled=cancelled,
                    )
                elif name in archives:
                    artifact = Artifact.from_archive(archives[name], name, cancelled=cancelled)
                else:
                    raise ValueError("Missing archive for selected element")
            except Cancelled:
                raise
            except (OSError, ValueError, tarfile.TarError, EOFError) as exc:
                yield ReadResult(name, error=str(exc))
                continue
            yield ReadResult(name, artifact)

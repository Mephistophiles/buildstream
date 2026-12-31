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
"""Transfer live checkout identities with their exact archive bytes."""

import hashlib
import json
import shutil
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from bst_tools import artifacts
from bst_tools.core.archive import check_cancelled
from bst_tools.core.json_input import read_json

from .size_evidence import archive_name, full_digest, measurement_source


def _copy(source, destination, cancelled):
    digest = hashlib.sha256()
    with source.open("rb") as src, destination.open("xb") as dst:
        while chunk := src.read(1024 * 1024):
            check_cancelled(cancelled)
            digest.update(chunk)
            dst.write(chunk)
        return {"sha256": digest.hexdigest(), "size": dst.tell()}


class Export:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.records = []
        self.published = False

    def add(self, artifact, name, key):
        provider = artifact.provider
        if provider.source != "checkout" or provider.element != name or not full_digest(key) or provider.key != key:
            raise ValueError(f"Export requires a full checkout key for {name}")
        filename = f"{len(self.records):06d}.tar"
        artifact.archive.check()
        digest = _copy(artifact.archive.path, self.directory / filename, artifact.archive.cancelled)
        artifact.archive.check()
        record = {"element": provider.element, "key": provider.key, "archive": filename, **digest}
        self.records.append(record)

    def publish(self):
        manifest = {"format_version": 1, "query": "size-export", "artifacts": self.records}
        temporary = self.directory / "manifest.tmp"
        temporary.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        temporary.rename(self.directory / "manifest.json")
        self.published = True


@contextmanager
def exporting(directory):
    if directory is None:
        yield None
        return
    export = Export(directory)
    export.directory.mkdir(mode=0o700)
    try:
        yield export
    finally:
        if not export.published:
            shutil.rmtree(export.directory)


def read_export(path, keys):
    """Check all qualified names and full keys before opening any archives."""
    manifest = read_json(path)
    if (
        not isinstance(manifest, dict)
        or type(manifest.get("format_version")) is not int
        or manifest["format_version"] != 1
        or manifest.get("query") != "size-export"
        or not isinstance(manifest.get("artifacts"), list)
    ):
        raise ValueError("Expected a bst-du export manifest v1")
    inputs = {}
    filenames = set()
    for record in manifest["artifacts"]:
        if not isinstance(record, dict) or set(record) != {"element", "key", "archive", "sha256", "size"}:
            raise ValueError("Invalid bst-du export record")
        name, filename = record["element"], record["archive"]
        if (
            not isinstance(name, str)
            or name not in keys
            or name in inputs
            or not archive_name(filename)
            or filename in filenames
        ):
            raise ValueError("Unknown or duplicate bst-du export element or invalid archive name")
        measurement = {"source": "export", **record}
        measurement_source(measurement, name, keys[name])
        inputs[name] = measurement
        filenames.add(filename)
    if inputs.keys() != keys.keys():
        raise ValueError("Incomplete bst-du export for the selected snapshot")
    return inputs


def verified_inputs(path, inputs, cancelled):
    """Scan only the verified private copy, retaining one archive at a time."""
    for name, measurement in inputs.items():
        source = Path(path).parent / measurement["archive"]
        if source.is_symlink() or not source.is_file() or source.stat().st_size != measurement["size"]:
            raise ValueError(f"Missing or changed bst-du export archive for {name}")
        with TemporaryDirectory(prefix="bst-du-") as tmp:
            private = Path(tmp) / "files.tar"
            digest = _copy(source, private, cancelled)
            if any(measurement[field] != value for field, value in digest.items()):
                raise ValueError(f"Archive digest mismatch for {name}")
            yield from artifacts.read_many([name], archives={name: private}, cancelled=cancelled)

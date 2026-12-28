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
"""ELF projection shared by archived, exported and local CAS artifacts."""

import elftools

from bst_tools.artifacts import Artifact
from bst_tools.core.paths import normalize_path
from bst_tools.core.process import Cancelled
from .elf import read_elf

NAMESPACE = "bst-elf-v1:pyelftools-" + elftools.__version__


def _parse(stream):
    return read_elf(stream) if stream.read(4) == b"\x7fELF" else None


def inspect(artifact, *, max_elf_size):
    records, errors = [], []
    owner = artifact.provider.element
    for name, source in artifact.entries.items():
        path = normalize_path(name)
        kind = source["type"]
        entry = {
            "id": owner + "::" + path,
            "owner": owner,
            "path": path,
            "kind": kind,
            "size": source.get("size", 0),
            "mode": source.get("mode"),
        }
        if artifact.index is not None:
            entry["executable"] = source.get("executable", False)
        if kind in ("symlink", "hardlink"):
            entry["target"] = source["target"]
        if kind == "file" and source.get("elf", True):
            try:
                if source["size"] > max_elf_size:
                    if artifact.has_elf_header(name):
                        raise ValueError("ELF exceeds --max-elf-size")
                else:
                    elf = artifact.analyze(name, NAMESPACE, _parse)
                    if elf is not None:
                        entry.update(sha256=source["sha256"], elf=elf)
            except Cancelled:
                raise
            except (OSError, ValueError) as error:
                errors.append({"owner": owner, "path": path, "message": str(error)})
        records.append(entry)
    return records, errors


def scan(path, owner, *, max_elf_size=512 * 1024 * 1024):
    return inspect(Artifact.from_archive(path, owner), max_elf_size=max_elf_size)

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
"""Measure local explorer comparisons and presence checks using a disposable cache."""

import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from bst_tools.cas.explore import explore
from bst_tools.cas.index import Index
from bst_tools.cas.reapi import Artifact, Directory


def put(index, data):
    digest = hashlib.sha256(data).hexdigest()
    path = index.cas_directory / "objects" / digest[:2] / digest[2:]
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(data)
    return digest, len(data)


def tree(index, files):
    directory = Directory()
    for name, (digest, size) in sorted(files.items()):
        node = directory.files.add(name=name)
        node.digest.hash, node.digest.size_bytes = digest, size
    return put(index, directory.SerializeToString())


def publish(index, name, key, root):
    artifact = Artifact(version=2, strong_key=key)
    artifact.files.hash, artifact.files.size_bytes = root
    path = index.cas_directory.parent / "artifacts/refs/p" / name / key
    path.parent.mkdir(parents=True, exist_ok=True)
    staged = index.cas_directory.parent / "next-ref"
    staged.write_bytes(artifact.SerializeToString())
    staged.replace(path)


def turnover(index):
    a, b = [tree(index, {"bin": put(index, value)}) for value in (b"AAA", b"BBB")]
    publish(index, "lib", "c" * 64, a)
    publish(index, "tool", "d" * 64, b)
    publish(index, "llvm", "a" * 64, a)
    baseline = index.cas_directory.parent / "before.jsonl"
    before = explore(index, top=None, inventory=baseline)
    publish(index, "llvm", "a" * 64, b)
    after = explore(index, compare=baseline, top=None)

    def exclusive(report):
        return {row["element"]: row["exclusive_bytes"] for row in report["rows"]}

    return {"before": exclusive(before), "after": exclusive(after), "comparison": after["comparison"]}


def replacement(index):
    a, b = [tree(index, {"bin": put(index, value)}) for value in (b"AAA", b"BBBB")]
    key = "a" * 64
    publish(index, "llvm", key, a)
    original = index.tree

    def replace_after_read(digest):
        rows = original(digest)
        publish(index, "llvm", key, b)
        return rows

    with patch.object(index, "tree", replace_after_read):
        during = explore(index)
    quiet = explore(index)
    return {
        "complete": during["complete"],
        "errors": len(during["errors"]),
        "during_bytes": during["unique_bytes"],
        "quiet_bytes": quiet["unique_bytes"],
    }


def shared(index, *, trees=64, paths=32):
    common = put(index, b"libshared")
    files = {f"lib{i}": common for i in range(paths)}
    for number in range(trees):
        key = f"{number:064x}"
        root = tree(index, {**files, "other": put(index, key.encode())})
        publish(index, "llvm", key, root)

    result = {}
    for label in ("cold", "warm"):
        before = index.stats()
        with patch.object(index, "_open", wraps=index._open) as calls:
            scan = explore(index)
        after = index.stats()
        assert scan["complete"] and scan["unique_bytes"] == 9 + trees * 64
        assert scan["rows"][0]["variants"] == trees
        result[label] = {
            "tree_hits": after["hits"] - before["hits"],
            "unique_bytes": scan["unique_bytes"],
            "variants": scan["rows"][0]["variants"],
            **{key: after[key] - before[key] for key in ("directory_verifications", "file_probes", "file_reads")},
            "shared_blob_opens": sum(call.args[0] == f"{common[0]}/{common[1]}" for call in calls.call_args_list),
        }
        assert result[label]["shared_blob_opens"] == 2
        assert result[label]["file_probes"] == 2 * (trees + 1)
        assert result[label]["file_reads"] == 0
    return result


if __name__ == "__main__":
    for case in (turnover, replacement, shared):
        with TemporaryDirectory() as work:
            root = Path(work)
            (root / "cas/objects").mkdir(parents=True)
            with Index(root / "cas", root / "index.db") as cache:
                print(json.dumps({case.__name__: case(cache)}, sort_keys=True))

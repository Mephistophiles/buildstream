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
"""Generate and replay a large private observation without a CAS or a project."""

import json
import resource
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from bst_tools.cas.observation import save
from bst_tools.cas.turnover import turnover


def run(root, count):
    paths = [root / "one.jsonl", root / "two.jsonl"]
    with closing(sqlite3.connect("")) as db:
        db.execute(
            "CREATE TABLE files(tree INTEGER, digest BLOB, size INTEGER, PRIMARY KEY(tree,digest)) WITHOUT ROWID"
        )
        db.executemany("INSERT INTO files VALUES (0,?,1)", ((i.to_bytes(32, "big"),) for i in range(count)))
        content = SimpleNamespace(db=db, trees={"f" * 64 + "/1": 0}, index=SimpleNamespace(check=lambda: None))
        packages = {"p/tool": {"p/tool/alias": ("a" * 64, (0, None))}}
        for seq, path in enumerate(paths, 1):
            header = {
                "worker": "fixture",
                "cas_directory": "/offline/cas",
                "refs_directory": "/offline/refs",
                "scope": "files",
                "sequence": seq,
                "started_ns": 2 * seq,
                "finished_ns": 2 * seq + 1,
            }
            save(path, header, content, packages, count)
    report = turnover(paths)
    change = report["intervals"][0]["delta"]
    assert change["retained_bytes"] == count and change["lost_bytes"] == change["added_bytes"] == 0
    assert report["rows"][0]["peak_exclusive_bytes"] == count
    return {
        "bytes_per_file": paths[0].stat().st_size,
        "members_per_file": count,
        "peak_rss_bytes": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        * (1 if sys.platform == "darwin" else 1024),
    }


if __name__ == "__main__":
    with TemporaryDirectory() as work:
        result = run(Path(work), 1_000_000)
        assert result["bytes_per_file"] > 64 * 1024**2
        print(json.dumps(result))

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
"""Offline checks for the fixed Linux trace experiment."""

import runpy
from pathlib import Path

PROBE = runpy.run_path(str(Path(__file__).parents[1] / "benchmarks" / "trace_build.py"))


def test_only_successful_fixture_observations():
    lines = [
        'execve("/usr/bin/clang", ["clang", "-c", "private-arg"], 0x123) = 0',
        'openat(AT_FDCWD, "/usr/include/used.h", O_RDONLY) = 3',
        'openat(AT_FDCWD, "/usr/include/unused.h", O_RDONLY) = -1 ENOENT',
        'openat(AT_FDCWD, "/private/path", O_RDONLY) = 4',
        'execve("/missing", ["/usr/bin/ninja"], 0x123) = -1 ENOENT',
    ]
    assert PROBE["witnesses"](lines) == ["/usr/bin/clang", "/usr/include/used.h"]


def test_ambiguous_staging_does_not_assign_a_provider():
    stage = {
        "element": "app.bst",
        "kind": "stage",
        "provider": "used.bst",
        "artifact": "demo/used/key",
        "paths": ["include/used.h"],
        "destination": "/usr",
    }
    paths = ["/usr/include/used.h"]
    rows = [stage, dict(stage, element="other.bst")]
    assert PROBE["attribute"]("app.bst", rows, paths)[0]["provider"] == "used.bst"
    rows.append(dict(stage, provider="other.bst"))
    assert PROBE["attribute"]("app.bst", rows, paths)[0]["provider"] is None
    assert not PROBE["attribute"]("app.bst", rows, [])

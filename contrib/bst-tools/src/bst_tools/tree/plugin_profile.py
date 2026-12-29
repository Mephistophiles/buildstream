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
"""Explicit, data-only plugin pins. Never interpret project.conf as a profile."""

import re
from pathlib import Path

LIVE_BST_VERSION = "2.8.2"
_NAME = r"[a-zA-Z0-9](?:[a-zA-Z0-9._-]{0,126}[a-zA-Z0-9])?"
_PIN = re.compile(rf"({_NAME})\s*==\s*([0-9a-zA-Z][0-9a-zA-Z.!+_-]{{0,127}})")
_SPEC = r"(?:==|!=|~=|>=?|<=?)\s*[0-9a-zA-Z][0-9a-zA-Z.!+_*-]{0,127}"
_CONSTRAINT = re.compile(rf"({_NAME})\s*({_SPEC}(?:\s*,\s*{_SPEC})*)")


def normalize(name):
    if not isinstance(name, str) or not re.fullmatch(_NAME, name):
        raise ValueError("Invalid distribution name")
    return re.sub(r"[-_.]+", "-", name).lower()


def read_profile(path, *, constraints=False):
    """Accept one distribution per line. Leave version semantics to pip."""
    with Path(path).open("rb") as stream:
        raw = stream.read(65537)
    if len(raw) > 65536:
        raise ValueError("Plugin file exceeds 64 KiB")
    entries = {}
    for number, line in enumerate(raw.decode("utf-8").splitlines(), 1):
        line = line.partition("#")[0].strip()
        if not line:
            continue
        match = (_CONSTRAINT if constraints else _PIN).fullmatch(line)
        if not match:
            expected = (
                "a package version constraint"
                if constraints
                else "a package==version pin"
            )
            raise ValueError(f"Expected {expected} on line {number}")
        name = normalize(match[1])
        if name in entries:
            raise ValueError(f"Duplicate distribution {name} on line {number}")
        if not constraints and name in {
            "buildstream",
            "bst-tools",
            "bst-tools-strace",
            "pip",
            "pipx",
        }:
            raise ValueError(
                f"Cannot inject {name} as a plugin. Recorder requires BuildStream=={LIVE_BST_VERSION}."
            )
        entries[name] = re.sub(r"\s+", "", match[2])
    if not entries and not constraints:
        raise ValueError("Empty plugin profile")
    return entries

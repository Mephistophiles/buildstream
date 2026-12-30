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
"""Ordered ownership of normalized paths within one selection or staging attempt."""

from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class Owner:
    element: str
    artifact: str | None
    details: dict | None = field(default=None, compare=False)


class PathOwners:
    """An overlap never selects a winner. Repeating an identity adds no ambiguity."""

    def __init__(self):
        # Most files have one owner. Allocate ordered sets only for actual overlaps.
        self._first = {}
        self._overlaps = {}

    def add(self, path, owner):
        first = self._first.setdefault(path, owner)
        if first != owner:
            if path not in self._overlaps:
                self._overlaps[path] = {first: None}
            self._overlaps[path][owner] = None
        return first

    def unique(self, path):
        """Return None for a conflict. An unrecorded path is a separate error."""
        return None if path in self._overlaps else self._first[path]

    def candidate_count(self, path):
        """The first N candidates remain stable as later owners arrive."""
        if path in self._overlaps:
            return len(self._overlaps[path])
        return int(path in self._first)

    def candidates(self, path):
        if path in self._overlaps:
            return tuple(self._overlaps[path])
        return (self._first[path],) if path in self._first else ()

    def items(self):
        for path in self._first:
            yield path, self.candidates(path)

    def clear(self):
        self._first.clear()
        self._overlaps.clear()

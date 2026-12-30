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
"""Strict decoding, with separate bounds for documents, records and batches."""

import io
import json
import math
import sys

DOCUMENT_LIMIT = 64 * 1024 * 1024
RECORD_LIMIT = 8 * 1024 * 1024
BATCH_LIMIT = 256 * 1024 * 1024
NESTING_LIMIT = 256


def _limit(value):
    if type(value) is not int or not 0 < value < sys.maxsize:
        raise ValueError("Expected a positive byte limit below sys.maxsize")
    return value


class Budget:
    """Share one byte allowance across an operation's input files."""

    def __init__(self, limit=None):
        self.limit = BATCH_LIMIT if limit is None else _limit(limit)
        self.remaining = self.limit

    def charge(self, size):
        if size > self.remaining:
            raise ValueError("Aggregate input byte limit exceeded")
        self.remaining -= size


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key {key[:80]!r}")
        result[key] = value
    return result


def _finite(text):
    value = float(text)
    if not math.isfinite(value):
        raise ValueError(f"Non-finite JSON number {text[:80]}")
    return value


def _check_depth(value):
    # CPython versions differ in the nesting accepted by the JSON decoder.
    # Store only one iterator per open container, even for wide arrays.
    stack = [iter((value,))]
    while stack:
        for child in stack[-1]:
            if isinstance(child, (dict, list)):
                if len(stack) > NESTING_LIMIT:
                    raise ValueError(f"JSON nesting exceeds {NESTING_LIMIT} levels")
                stack.append(iter(child.values() if isinstance(child, dict) else child))
                break
        else:
            stack.pop()


def decode(raw):
    try:
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        value = json.loads(raw, object_pairs_hook=_object, parse_float=_finite, parse_constant=_finite)
        # Each nested container needs at least two delimiters.
        if len(raw) > 2 * NESTING_LIMIT:
            _check_depth(value)
        return value
    except RecursionError as exc:
        raise ValueError("JSON nesting too deep") from exc


def bounded(stream, budget=None):
    """Read through EOF, including streams which return short reads."""
    limit = DOCUMENT_LIMIT if budget is None else min(DOCUMENT_LIMIT, budget.remaining)
    data = io.BytesIO()
    size = 0
    while chunk := stream.read(min(1024 * 1024, limit - size + 1)):
        if isinstance(chunk, str):
            chunk = chunk.encode("utf-8")
        size += len(chunk)
        if size > DOCUMENT_LIMIT:
            raise ValueError(f"Document exceeds {DOCUMENT_LIMIT} bytes")
        if budget is not None:
            budget.charge(len(chunk))
        data.write(chunk)
    return data.getvalue()


def document(stream, budget=None):
    try:
        return decode(bounded(stream, budget))
    except ValueError as exc:
        raise ValueError(f"{getattr(stream, 'name', 'input')}: {exc}") from exc


def read_json(path, budget=None):
    with open(path, "rb") as stream:
        return document(stream, budget)


def records(stream, *, budget, limit=None, label="JSON Lines", budget_label=None):
    """Yield numbered, newline-terminated JSON records from a binary stream."""
    limit = RECORD_LIMIT if limit is None else _limit(limit)
    number = 0
    while line := stream.readline(min(budget.remaining, limit) + 1):
        number += 1
        if len(line) > limit or len(line) > budget.remaining:
            if len(line) > limit:
                reason = f"Record byte limit {limit}"
            else:
                reason = f"{budget_label} {budget.limit}" if budget_label else "Aggregate byte limit"
            raise ValueError(f"{label} byte limit exceeded at line {number} ({reason})")
        budget.charge(len(line))
        try:
            if not line.endswith(b"\n"):
                raise ValueError("Truncated JSON Lines record")
            row = decode(line)
        except ValueError as exc:
            raise ValueError(f"{label} record {number}: {exc}") from exc
        yield number, row

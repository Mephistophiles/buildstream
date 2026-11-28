#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Verify saved bst show output from a project made by generate.py."""

import argparse
import hashlib
import re
import sys

from generate import FANOUT, child_indices, element_name


def verify(lines, count, fanout, mode):
    seen = bytearray(count)
    digest = hashlib.sha256()
    for line_number, line in enumerate(lines, start=1):
        digest.update(line)
        fields = line.decode("utf-8").split()
        if len(fields) != (1 if mode == "names" else 3):
            raise ValueError(f"line {line_number}: unexpected number of fields")
        name = fields[0]
        index = 0 if name == "root.bst" else int(name.rsplit("/", 1)[-1].removesuffix(".bst"))
        if not 0 <= index < count or name != element_name(index) or seen[index]:
            raise ValueError(f"line {line_number}: unexpected or duplicate element {name}")
        seen[index] = 1
        if mode != "names":
            state = "cached"
            if mode == "cold":
                state = "waiting" if child_indices(index, count, fanout) else "buildable"
            if fields[1] != state or not re.fullmatch("[0-9a-f]{64}", fields[2]):
                raise ValueError(f"line {line_number}: unexpected state or cache key for {name}")
    total = seen.count(1)
    if total != count:
        raise ValueError(f"expected {count} elements, found {total}")
    print(f"{total} elements verified, stdout SHA-256 {digest.hexdigest()}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("count", type=int)
    parser.add_argument("mode", choices=("names", "cold", "warm"))
    parser.add_argument("--fanout", type=int, default=FANOUT)
    args = parser.parse_args()
    if min(args.count, args.fanout) < 1:
        parser.error("count and fanout must be positive")
    try:
        verify(sys.stdin.buffer, args.count, args.fanout, args.mode)
    except ValueError as error:
        sys.exit(str(error))

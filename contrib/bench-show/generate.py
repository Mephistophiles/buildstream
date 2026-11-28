#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Generate a BuildStream project with an exact number of reachable stack elements."""

import argparse
import platform
import sys
from pathlib import Path


FANOUT = 100
FILES_PER_DIRECTORY = 1000


def element_name(index):
    if index == 0:
        return "root.bst"
    return f"{index // FILES_PER_DIRECTORY:06d}/{index}.bst"


def child_indices(index, count, fanout):
    first = fanout * index + 1
    return range(first, min(first + fanout, count))


def create_project(directory):
    directory.mkdir(parents=True, exist_ok=False)
    elements = directory / "elements"
    elements.mkdir()
    config = "name: bench\nmin-version: '2.0'\nelement-path: elements\ndefaults:\n  targets: [root.bst]\n"
    if sys.platform == "darwin" and platform.machine() == "arm64":
        config += "sandbox:\n  build-arch: aarch64\n"
    (directory / "project.conf").write_text(config, encoding="utf-8")
    return elements


def generate(directory, count, fanout):
    elements = create_project(directory)
    for index in range(count):
        path = elements / element_name(index)
        if index == 1 or (index > 0 and index % FILES_PER_DIRECTORY == 0):
            path.parent.mkdir()
        data = "kind: stack\n"
        children = child_indices(index, count, fanout)
        if children:
            data += "depends:\n" + "".join(f"- {element_name(child)}\n" for child in children)
        path.write_text(data, encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="new project directory")
    parser.add_argument("count", type=int, help="total number of elements, including root.bst")
    parser.add_argument("--fanout", type=int, default=FANOUT, help="maximum children per element (default: 100)")
    args = parser.parse_args()
    if min(args.count, args.fanout) < 1:
        parser.error("count and fanout must be positive")
    generate(args.directory, args.count, args.fanout)

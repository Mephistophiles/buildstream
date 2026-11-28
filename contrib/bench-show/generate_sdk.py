#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Generate parallel consumers of a shared SDK and a graph of the same size for comparison."""

import argparse
from pathlib import Path

from generate import create_project


def generate(directory, count, control):
    elements = create_project(directory)

    def stack(name, dependencies):
        data = "kind: stack\n"
        if dependencies:
            data += "depends:\n" + "".join(f"- {dep}\n" for dep in dependencies)
        (elements / name).write_text(data, encoding="utf-8")

    libraries = [f"lib{i}.bst" for i in range(count)]
    consumers = [f"pkg{i}.bst" for i in range(count)]
    stack("root.bst", ["sdk.bst", *consumers])
    stack("sdk.bst", libraries)
    for library, consumer in zip(libraries, consumers):
        stack(library, [])
        stack(consumer, [library if control else "sdk.bst"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="new project directory")
    parser.add_argument("count", type=int, help="number of consumers (total elements: 2 * count + 2)")
    parser.add_argument("--control", action="store_true", help="give each consumer its own library")
    args = parser.parse_args()
    if args.count < 1:
        parser.error("count must be positive")
    generate(args.directory, args.count, args.control)

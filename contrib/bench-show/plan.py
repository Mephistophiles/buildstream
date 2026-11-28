#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Time the installed BuildStream planner on the same tree as generate.py."""

import argparse
import resource
import sys
import time

from buildstream._pipeline import _Planner
from generate import FANOUT, child_indices


def benchmark(count, fanout):
    class Node:
        __slots__ = ("index", "rank")

        def __init__(self, index):
            self.index = index

        def _dependencies(self, scope, *, recurse):
            # A stack declares the same direct dependencies in both scopes.
            return (nodes[child] for child in child_indices(self.index, count, fanout))

        def _set_depth(self, rank):
            self.rank = rank

    nodes = [Node(index) for index in range(count)]
    planner = _Planner()
    start = time.perf_counter()
    plan = planner.plan([nodes[0]])
    seconds = time.perf_counter() - start

    # Stable planner order on this tree is deepest level first, then file index.
    levels = []
    first, width = 0, 1
    while first < count:
        levels.append(range(first, min(first + width, count)))
        first += width
        width *= fanout
    expected = (index for level in reversed(levels) for index in level)
    assert len(plan) == count
    for rank, index in enumerate(expected):
        assert plan[rank] is nodes[index] and nodes[index].rank == rank

    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    rss_mib = rss / (1024**2 if sys.platform == "darwin" else 1024)
    print(f"{count} elements, planner {seconds:.6f} s, process peak RSS {rss_mib:.1f} MiB")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("count", type=int)
    parser.add_argument("--fanout", type=int, default=FANOUT)
    args = parser.parse_args()
    if min(args.count, args.fanout) < 1:
        parser.error("count and fanout must be positive")
    benchmark(args.count, args.fanout)

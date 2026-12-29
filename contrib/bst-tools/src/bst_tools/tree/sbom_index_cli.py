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
"""Open the optional local index only after validating the selected mode."""

import json
import sys
from contextlib import contextmanager
from pathlib import Path


def validate_index(args):
    if args.index_stats and args.index is None:
        raise ValueError("--index-stats requires --index DB")
    if args.index is not None and not (args.report or args.release_scope or args.containment):
        raise ValueError("--index requires --report, --release-scope or --containment")


@contextmanager
def query_index(args):
    if args.index is None:
        yield None
        return
    from .sbom_index import open_index

    target = Path(args.index).resolve()
    roots = [directory for _, directory in args.bundle or ()]
    if args.containment:
        roots.append(args.containment)
    if any(target.is_relative_to(Path(root).resolve()) for root in roots):
        raise ValueError("Keep the local index outside release directories")
    kind = "native" if args.report else "release"
    with open_index(args.index, kind) as index:
        yield index
    if args.index_stats:
        print(json.dumps(index.stats, sort_keys=True), file=sys.stderr)

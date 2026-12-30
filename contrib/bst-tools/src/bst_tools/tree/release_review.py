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
"""Revalidate two pinned collections and compare the resulting downstream evidence."""

import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from .nested_tar import Limits
from .release_compare import compare
from .release_expectations import DestinationReview
from .release_search import query
from .release_variant import CachedVariant

_Bindings = Sequence[tuple[str, str | Path]]


@dataclass(frozen=True)
class ReleaseInputs:
    """One local scope with explicit alias, output and input bindings."""

    scope: str | Path
    bundles: _Bindings
    assembly: str | Path | None = field(default=None, kw_only=True)
    expectations: str | Path | None = field(default=None, kw_only=True)
    attachments: _Bindings = field(default=(), kw_only=True)
    traces: _Bindings = field(default=(), kw_only=True)


def search_limits(*, max_depth=None, max_entries=None, max_paths=None, timeout=None, max_expanded_bytes=None):
    """Start an independent traversal budget for one search."""
    options = {}
    for key, value in (
        ("depth", max_depth),
        ("entries", max_entries),
        ("paths", max_paths),
        ("expanded_bytes", max_expanded_bytes),
    ):
        if value is not None:
            if type(value) is not int or value < 1:
                raise ValueError(f"Expected a positive integer limit for {key}")
            options[key] = value
    if options.get("depth", 0) > 64 or options.get("paths", 0) > 1000:
        raise ValueError("Containment limits are at most 64 hops and 1000 paths")
    if timeout is not None:
        if type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("Expected a finite positive timeout")
        options["timeout"] = timeout
    return Limits(**options)


def compare_releases(
    before: ReleaseInputs,
    after: ReleaseInputs,
    *,
    output=None,
    from_release=None,
    element=None,
    digest=None,
    cas_variant=None,
    relation=None,
    source_path=None,
    member=None,
    fail_on_new=False,
    forbidden=(),
    require_complete=False,
    index=None,
    max_depth=None,
    max_entries=None,
    max_paths=None,
    timeout=None,
):
    """Run the same selector on both sides. Inspect policy.status in the v1 report."""
    selectors = {"output": output, "from_release": from_release, "element": element, "digest": digest}
    start = {k: v for k, v in selectors.items() if v is not None}
    if cas_variant is not None:
        if start or not isinstance(cas_variant, CachedVariant):
            raise ValueError("Select one cached variant for both scopes")
    elif len(start) != 1 or not all(isinstance(v, str) and v for v in start.values()):
        raise ValueError("Select --output, --from-release, --element, --digest or --cas-variant for both scopes")
    if (before.assembly is None) != (after.assembly is None):
        raise ValueError("Supply both --before-assembly and --after-assembly")
    expected = "assembled" if before.assembly is not None else "contained"
    if relation not in (None, expected):
        raise ValueError(f"Expected --relation {expected} for this comparison")
    if type(fail_on_new) is not bool or type(require_complete) is not bool:
        raise ValueError("Expected boolean release policies")
    if (
        isinstance(forbidden, (str, bytes))
        or not isinstance(forbidden, Sequence)
        or not all(isinstance(repo, str) for repo in forbidden)
    ):
        raise ValueError("Supply forbidden repositories as a sequence of names")

    if before.assembly is None and (before.expectations is not None or after.expectations is not None):
        raise ValueError("Destination expectations require assembly plans")
    reviews = {"before": DestinationReview(before.expectations), "after": DestinationReview(after.expectations)}

    def search(inputs, side):
        return query(
            inputs.scope,
            inputs.bundles,
            **start,
            cas_variant=cas_variant,
            relation=expected,
            assembly=inputs.assembly,
            attachments=inputs.attachments,
            traces=inputs.traces,
            source_path=source_path,
            member=member,
            limits=search_limits(max_depth=max_depth, max_entries=max_entries, max_paths=max_paths, timeout=timeout),
            review=reviews[side],
            index=index,
        )

    baseline = search(before, "before")
    candidate = search(after, "after")
    return compare(
        baseline,
        candidate,
        selector={"cas_variant": cas_variant.selector()} if cas_variant else start,
        inventories={side: review.inventories for side, review in reviews.items()},
        expectations={side: review.checks for side, review in reviews.items() if review.checks is not None},
        fail_on_new=fail_on_new,
        forbidden=forbidden,
        require_complete=require_complete,
    )

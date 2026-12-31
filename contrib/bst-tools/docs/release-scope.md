# Find consumers across repositories

Publish a [release directory](releases.md) alongside each release. In the
consumer's CI job record the resolved inputs and check the bytes actually
received. A release coordinator collects those directories and freezes
their identities. The analysis reads only local files explicitly supplied
by the caller. It never resolves a branch, checks out code or contacts a
registry. The base wheel is sufficient. For repeated searches add
[`--index scope.db`](sbom-index.md) outside the release directories.

## Publish the three images separately

Use the tar files from the [three-image exercise](sbom.md#three-image-exercise).
Run this once in that directory. The three jobs use illustrative revisions
and reuse the same output ID. Each consumer takes the expected transport
identity from its upstream manifest. In production authenticate the upstream
manifest independently before trusting its contents.

```sh
python3 - <<'PY'
import hashlib, json, subprocess
from pathlib import Path

previous = None
for n, (name, repo, rev) in enumerate([
    ("base", "platform/base", "a"),
    ("sdk", "sdk/bundle", "b"),
    ("product", "product/device", "c"),
], 1):
    directory = name + "-dir"
    build = dict(id="job", repository=repo, revision=rev * 40,
                 source=".", source_state="clean", producer="make",
                 architecture="aarch64", configuration="release",
                 run="ci-42", attempt=1)
    spec = dict(format_version=1, release=name + "-42", builds=[build],
                outputs=[dict(id="img", build="job", slot="image")], inputs=[])
    args = ["bst-sbom", "--export-release", name + ".json", directory,
            "--artifact", "img", f"image{n}.tar"]
    if previous:
        raw = Path(previous, "manifest.json").read_bytes()
        upstream = json.loads(raw)
        origin = upstream["builds"][0]
        spec["inputs"].append(dict(
            id="dep", build="job", kind="archive", declaration="vendor.lock", line=3,
            repository=origin["repository"], revision=origin["revision"],
            release=upstream["release"], output="img", architecture="aarch64",
            manifest_sha256=hashlib.sha256(raw).hexdigest(),
            expected=upstream["outputs"][0]["transport"]))
        args.extend(["--verify-input", "dep", f"image{n-1}.tar"])
    Path(name + ".json").write_text(json.dumps(spec))
    subprocess.run(args, check=True)
    previous = directory
PY
```

## Freeze the expected set and replay it

```sh
bst-sbom --make-scope --bundle base base-dir --bundle sdk sdk-dir \
  --bundle product product-dir > scope.json

search_releases() {
    bst-sbom --release-scope scope.json --bundle base base-dir \
      --bundle sdk sdk-dir --bundle product product-dir "$@"
}

search_releases --from-release base
search_releases --source-revision platform/base aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa \
  --relation verified --json > verified.json
search_releases --output product:img --destination /recovery/sdk.tar
```

The verified query returns `sdk:img` directly and `product:img` through the
SDK. The last query starts in the product and follows `/recovery/sdk.tar`
then `/vendor/base.tar`. Both hops identify a native inventory by its digest
and file index. A loose file such as `/opt/codec.dat` needs separate copy
evidence to establish its origin. Use an [assembly plan](assembly.md)
for renamed, overwritten, transformed or linked files.

Keep the original `scope.json` in trusted release metadata. The pins include
each alias, manifest SHA-256, release, expected output IDs, repositories,
revisions and variants. Paths are local to each replay. Supply only the
available directories when replaying a partial collection. Regenerating
the scope from a subset would hide missing repositories. Replaying the
example without the SDK demonstrates this distinction.

```sh
bst-sbom --release-scope scope.json --bundle base base-dir \
  --bundle product product-dir --output base:img --relation verified --json > partial.json
```

## Follow a cached variant

Use this when a large package changes in
[`bst-cas explore`](cas.md#compare-before-and-after-a-build). To enable the
lookup, the producer must include `element`, `key` and `cas_tree` in the
[output declaration](releases.md) **before** publication. The simple Make
example above omits these fields. For a BuildStream output, record the
SHA-256 and size of the serialized installed files-root Directory in
`cas_tree`. Its size is the length of that Directory message in bytes.

Use the private `cas-observation` v1 from
[offline turnover](cas.md#rank-cache-turnover-offline). An existing
`cas-inventory` v1 from `bst-cas explore --inventory` also works.
If you need to collect new evidence, capture the two observations on
the same worker around the build.

```sh
bst-cas explore --worker linux-01 --sequence 1 --observation before.jsonl
# Run the build.
bst-cas explore --worker linux-01 --sequence 2 --observation after.jsonl
bst-cas turnover before.jsonl after.jsonl --sort changed --pattern 'private/base' --json > changes.json
jq '.rows[].deltas[] | .changed_key_examples // []' changes.json
```

With the pinned bundles and the `search_releases` function above, set
`KEY` to a full 64-digit strong key. You can also obtain it from the
package's `strong_keys` in the original `explore --json` summary.
Map the exact package (`private/base` here) to the publishing repository
and qualified element. The cache's normalized package name cannot identify a junction by itself.

```sh
follow_variant() {
    search_releases --cas-variant after.jsonl private/base "$KEY" \
      platform/base tools.bst:images/base.bst "$@"
}
follow_variant --relation verified
follow_variant --relation contained
follow_variant --assembly plan.json --source-path /usr/share/codec.dat --json
```

The base wheel can replay this offline after the worker cache is gone.
Keep the capture private. The reader validates the entire stream before
opening the release index. For an observation it checks the footer,
ID, scope, tree references and byte totals. A damaged record after the
selected ref invalidates the search. Use trusted captures since anyone
able to rewrite a file can also recalculate its ID.

For observations the private search report includes
`cas_variant.observation` with `id`, `sequence` and `scope`. Inventory v1
lacks that identity. The reader never follows the worker's recorded paths.
Private package names, worker paths and ref aliases stay out of the report.
The private capture and its ID stay out of release bundles and the
[SBOM index](sbom-index.md).

Read `cas_variant.candidates` for the scoped output IDs. For each matching
repository and element, `cas_variant.declarations[id]` compares the key
(`same_key`) and installed root (`files`). Only a matching key **and** a
matching SHA-256 and size qualify. Inspect `outputs[id].cas_tree`, `slot`
and `transport` for the published evidence. A repack may match this query
even if its transport changed. Equal archives under different keys remain
separate. Use `--digest` to select by transport alone.

- Aliases sharing a root count once. Multiple candidate slots are retained
  and marked `ambiguous`. Multiple observed files roots for one key also
  leave a coverage gap, even if only one matched a release.
- Missing observations, absent files trees and missing or conflicting
  same-key declarations leave gaps. A build tree never supplies evidence
  for installed files. An observation omits refs with no selected tree.
  In that case the key can be absent even when inventory v1 would have
  retained an alias without an installed root.
- `matches` and `result` still describe routes. A declaration can match
  with zero downstream consumers. Only verified inputs and the assembly
  replay can establish an assembled route. [Required destinations](release-review.md#required-destinations)
  are checked independently.

## Read the evidence

For a scoped output, use `outputs[id].build` to look up its optional entry
in `build_metadata.builds`. This v1 section records each accepted build's
declared tool pairs and snapshot digest and size once. `conflicts` lists
tool names with multiple versions. Text output shows declarations for
starts and returned routes. See [comparing build metadata](release-review.md#declared-build-metadata)
for how missing declarations affect a review.

Choose one starting point with `--from-release ALIAS`, `--output ALIAS:ID`,
`--source-revision REPO FULL_COMMIT`, `--element QUALIFIED_NAME`, [`--cas-variant`](#follow-a-cached-variant) or
`--digest TRANSPORT_SHA256`. The digest selects all matching outputs.
Add `--upstream` to follow dependencies in reverse. A `--destination PATH`
search implies upstream containment and can also run without a selector.
It filters the first hop inside each selected image. With `--assembly` it
selects a final file and follows surviving packaging steps instead.

| Relation | Evidence required on every hop |
| --- | --- |
| `declared` | A declaration resolves to a unique clean output by repository, release, revision, expected SHA-256 and size, plus any supplied pins. |
| `verified` | The consumer also checked its actual input bytes at publication. |
| `build-use` | A verified input has a matching [trace witness](releases.md#record-inputs-and-build-use) for this consuming output. |
| `contained` | A regular archive member has exactly the transport digest and length of an output. |
| `assembled` | A verified input and a surviving file-level packaging record. Selected separately with `--assembly PLAN`. |
| `all` (default) | Show import routes and containment routes separately. Each import hop lists its own evidence. |

In `sbom-release-search` v1, `matches` groups paths by repository, revision,
release, architecture, configuration and qualified output. Hops follow
query order while `source` and `consumer` retain their original roles.
Imports apply to builds. A verified import alone cannot prove shipment.
On a containment hop, `verified_input` names a corroborating import for
that build if available. Equal bytes can have several producers. Review
`alternatives` and `inputs` before attributing a copy to any one of them.

Inspect `coverage.complete` even when `result` is `found`. The example in
`partial.json` returns `unknown` with a `missing-repository` gap. An input
with only a tag has a separate `moving-ref` gap. The report preserves
unresolved declarations and stale, duplicate or rejected bundle statuses.
An empty complete search yields `no-match-in-scope`. This conclusion only
covers the selected records and relation. Incomplete results exit 0.
Invalid scope documents or conflicting arguments exit 2.

The defaults are 16 hops, 100 paths, 100000 inventory entries and 30 seconds
for traversal. Adjust `--max-depth`, `--max-paths`, `--max-entries` or
`--timeout`. Cycles and exhausted limits leave explicit gaps. Use the
[single-release archive scanner](containment.md) for additional inspection
of opaque nested archives when you have the original tar files.

# Review a release change offline

Start with two [pinned collections](release-scope.md). Keep the same bundle
aliases and output IDs across revisions. Use separate IDs for concurrently
shipped architectures. Preserve both original scope files even when some
bundles are unavailable.

The following Bash example uses the three-image exercise. To try it with
a single collection, set both variables to its directory. Then omit the
last `--after-bundle` pair to simulate a missing product.

```bash
old=release-42
new=release-43
inputs=(
    --compare-releases "$old/scope.json" "$new/scope.json" --output base:img
    --before-bundle base "$old/base-dir" --after-bundle base "$new/base-dir"
    --before-bundle sdk "$old/sdk-dir" --after-bundle sdk "$new/sdk-dir"
    --before-bundle product "$old/product-dir" --after-bundle product "$new/product-dir"
)
bst-sbom "${inputs[@]}"
bst-review "${inputs[@]}"
bst-sbom "${inputs[@]}" --fail-on-new --forbid-provider other/base \
    --require-complete --json > review.json
```

Both commands revalidate the bundles locally and run the same downstream
search twice. No original tar files or running BuildStream project are needed.
In `bst-review` use the arrow keys to select a file, Tab to scroll details,
`g` to see coverage, Enter on the row to return to its paths and `q` to exit.
Only the UI requires the TUI extra. Both commands accept the same
[policy options](#ci-policies) and traversal limits. Use `bst-sbom` for the
CI exit code. `bst-review` displays the decision and exits normally on
`q`. Python callers can use [compare_releases](../API.md#offline-release-comparisons)
to inspect the same report.

## Compare the same question

Use one common selector. Choose `--output ALIAS:ID` for one evolving
producer, `--from-release ALIAS` for all of its outputs, `--element NAME`
for a qualified element or `--digest SHA256` for the same archive bytes
from any producer. Both `bst-sbom` and `bst-review` also accept
[`--cas-variant CAPTURE PACKAGE KEY REPO ELEMENT`](release-scope.md#follow-a-cached-variant).
Both scopes use one validated observation or inventory. Press `g` in
`bst-review` to inspect each side's declarations. For an observation,
the panel also shows the sequence, scope and ID from `bst-cas turnover`.
To compare different captures against the same release, run one search
per capture.
A selector with no start on either side leaves the
comparison incomplete.

The default relation is `contained`. An intact archive member proves a
byte match. A verified import additionally links the consumer build to a
declared producer whose actual input bytes were checked. Identical archives
can have multiple owners. Review the manual producer associations before
trusting them. A digest alone cannot authenticate a publisher.

For unpacked files add both `--before-assembly OLD_PLAN` and
`--after-assembly NEW_PLAN` to replay [assembly](assembly.md) instead.
Supply bound native analyses with `--before-report ALIAS:OUTPUT FILE` and
`--after-report ALIAS:OUTPUT FILE`, or staged observations with
`--before-trace ALIAS:INPUT JOURNAL` and `--after-trace ALIAS:INPUT JOURNAL`.
Each side replays a [shared journal](releases.md#shared-input-journals)
once with its own byte, binding and work allowances. A warm inventory
index still requires verification of the private journal on each side.
Use `--source-path PATH` or `--member NAME` to narrow both searches.
Only surviving deliveries count. Results depend on the supplied plans.

## Read the comparison

Each row refers to a consumer output and a destination file. Paths are
matched first. A unique unmatched old and new path with the same SHA-256
counts as a move. Ambiguous copies stay separate. A verified provider
chain may change even if the bytes stay identical. Changed revision, run,
attempt or key can also change provenance without changing those bytes.

The v1 `sbom-release-comparison` JSON embeds both searches. For each
`changes[]` row, follow a witness's zero-based `match` and `path` into
the corresponding side's `matches[match].paths[path]`. Each hop points
to archive evidence or an assembly history record. The side's `outputs`
and `inputs` retain the manifest digests, producer identities and declarations.
Route findings use `policy.findings[].change` to index the same change
rows. A missing required path has its own side, output and path even if
there is no route to reference.

Check `coverage.complete` before using absence as evidence. Missing
outputs, incomplete searches, exhausted budgets, lost verification, changed
architecture, configuration, slot or attached loader profile can invalidate
a comparison. When evidence is incomplete, one-sided paths are marked
`missing-evidence`. A previously observed consumer missing from the
collection cannot count as a removal, even if its pin was dropped.

### Declared build metadata

If the base release changes only the declared clang version from 17.0.6
to 22.1.3, the SDK archive still reads `unchanged`. The detail for that
file shows the producer, both versions and the affected routes. In
`bst-review`, look for `tools` or `snapshot` in the **Build metadata**
column. The same comparison covers an intermediate SDK and the final
product, including files copied through assembly plans.

To list affected builds from the example above, run

```bash
jq '.build_metadata.changes[]? | {before, after, tools, missing_tools, snapshot, routes}' review.json
```

The optional `build_metadata` section has its own `format_version` of 1.
Each entry compares two build IDs. The same scoped output must occur in
the same role on both sides of a file comparison, with matching repository,
producer, element, architecture, configuration and slot. Build IDs may
change. An unrelated build or a new provider with identical bytes cannot
supply the other half of a comparison.

- Each `routes[]` entry names the output and its role as `producer`,
  `intermediate` or `consumer`. Its `change` indexes the top-level file
  rows. Its `before` and `after` arrays index that row's respective witness
  routes. All indices start at zero. Check each route's `verified` flag,
  especially for alternative producers of identical bytes.
- Tools are compared by name. Reordering and repeating a pair have no
  effect. Multiple distinct versions of one name produce `conflict`
  with all versions retained, even if both declarations agree.
- With two explicit lists, an absent name has versions `[]` and can
  yield `added` or `removed`. An omitted list sets `missing_tools` to the
  affected side. Its versions are `null` and the comparison is `unknown`
  unless there is a conflict.
- A saved snapshot changes when either its SHA-256 or byte size changes.
  A snapshot present on only one side yields `unknown`.

The declarations come from the [release manifest](releases.md). They
cannot prove that a tool ran or that a specific snapshot produced a file.
They leave inclusion evidence, coverage and CI policy decisions unchanged.
If both collections lack declarations the section is omitted.

### Partial packaging plans

For assembled comparisons, each destination on a selected route is checked
against the other side's regular-file inventory and final writes. Suppose a
plan copies `/a` to `/x` and `/b` to `/y` in the SDK. Dropping the first step
while both files remain leaves `/x` unexplained. The comparison reports
`missing-evidence` even if the new plan still describes `/y`. The same
check on the baseline prevents a false new inclusion.

Look for `unmapped-destination` in the comparison's `coverage.gaps`.
The `side` names the incomplete plan, `record` identifies its consumer
output and `path` identifies the file. Use `--destination` with that
side's scope and plan to inspect the file. A verified final write by
another provider can explain a replacement. A confirmed absence from
the inventory can explain a removal. Equal bytes alone cannot explain
a file left at the old path of an apparent move.

With no expectations file these checks cover only destinations reached
on at least one side. Preserve the full packaging records alongside the
inventories.

## Required destinations

A missing copy can disappear from **both** plans. Define required regular
files from the product specification independently of the packaging
steps. Use one JSON file per side and pin it to the SHA-256 of that side's
exact scope bytes. For example, run this in the same shell as the
`inputs` example above.

```bash
for dir in "$old" "$new"; do
    scope_sha=$(sha256sum "$dir/scope.json" | cut -d' ' -f1)
    cat > "$dir/expected.json" <<EOF
{
  "format_version": 1,
  "scope_sha256": "$scope_sha",
  "paths": [{"output": "product:img", "path": "/opt/codec.dat"}]
}
EOF
done
checks=(
    --before-assembly "$old/plan.json" --after-assembly "$new/plan.json"
    --before-expectations "$old/expected.json" --after-expectations "$new/expected.json"
    --source-path /usr/share/codec.dat --require-complete
)
bst-sbom "${inputs[@]}" "${checks[@]}" --json > review.json
bst-review "${inputs[@]}" "${checks[@]}" --index review.db
```

Either side can have expectations. Use both for requirements that apply
to both releases. Keep the two assembly plans even for a one-sided check.
Supply 1 to 100,000 distinct pairs of scoped output ID and canonical
absolute path. Unknown outputs, duplicate pairs, duplicate file bindings
and stale scope pins are invalid. The checks use the entire inventory
and final writes regardless of route filters. A matching digest elsewhere
does not establish who wrote this file.

Press `g` in review or inspect `expectations.before.paths` and
`expectations.after.paths` in JSON. Each side retains the digest and
size of its expectations file under `manifest`.

| Reason | Interpretation |
| --- | --- |
| `verified-write` | All sources of the final write passed assembly checks. See the zero-based `step` in that side's history. |
| `verified-replacement` | A later verified write superseded an earlier write to this exact destination. |
| `documented-generated` | The release owner documented local generation and its bytes match the inventory. No producer route is inferred. |
| `required-path-absent` | A complete inventory contains no regular file at that path. This is a policy finding, even without route changes. |
| `unmapped-destination` | The file exists without a verified final writer or documented generation. |
| `missing-output`, `missing-inventory`, `incomplete-assembly` | Evidence is missing or a traversal stopped. The check cannot establish a delivery. |

For a file generated during packaging, add a `generated` object to
its path entry. For example, an empty marker could use

```json
{
  "output": "product:img",
  "path": "/opt/installed",
  "generated": {
    "reason": "The installer creates this empty marker after configuration",
    "sha256": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
    "size": 0
  }
}
```

Use a printable explanation of up to 512 characters. A conflicting
assembly writer or a mismatched identity invalidates the declaration.
The explanation is a manual assertion and appears in the review report.

## CI policies

| Option | Condition |
| --- | --- |
| `--fail-on-new` | A new confirmed consumer or an additional delivered file. A move alone passes. |
| `--forbid-provider REPO` | A verified chain in the candidate includes this exact repository. Repeat for more repositories. A file with only byte matches lacks the required provider evidence. |
| `--require-complete` | Require full evidence even when no inclusion or provider rule is set. |

A confirmed missing required file exits 1. Incomplete evidence appears
in `coverage.gaps` and by itself exits 0 unless one of the three options
above requires complete evidence. Success exits 0, confirmed
findings exit 1, and invalid or required-but-incomplete evidence exits 2.
Status 2 takes precedence over findings. Preserve the report even on a
nonzero exit. The separate [ELF baseline check](../README.md#exporting-spdx-and-checking-image-regressions)
still checks newly unresolved runtime requirements.


## Three-repository check

Run the [executable exercise](../tests/core/release_workflow.py) from the
repository root with the base wheel installed in the active environment.

```sh
python3 contrib/bst-tools/tests/core/release_workflow.py
```

The exercise creates a temporary collection for `platform/base`,
`sdk/bundle` and `product/device`. It extends the [three images](sbom.md#three-image-exercise)
with two loose files copied through the SDK. It verifies each import,
removes the original tars and producer specs, and freezes the scope.
Direct and indexed searches must return identical JSON for verified
imports, containment and assembly.

Three comparisons use the same pinned bytes. Complete copy records
pass with status 0. Forbidding the verified provider `platform/base`
returns 1. Removing only the product's codec copy from the candidate
plan leaves `/opt/codec.dat` in the image inventory. The strict
comparison returns 2 with `unmapped-destination` on the after side.
The SDK copy stays unchanged. The exercise then requires the product path
on both sides. Omitting both copies yields two localized gaps and strict
status 2. Restoring either clears only its own gap. Restoring both exits
0. Direct and indexed results agree after the archives have been deleted.

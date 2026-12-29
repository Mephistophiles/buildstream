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
from any producer. A selector with no start on either side leaves the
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
`policy.findings[].change` indexes the same change rows.

Check `coverage.complete` before using absence as evidence. Missing
outputs, incomplete searches, exhausted budgets, lost verification, changed
architecture, configuration, slot or attached loader profile can invalidate
a comparison. When evidence is incomplete, one-sided paths are marked
`missing-evidence`. A previously observed consumer missing from the
collection cannot count as a removal, even if its pin was dropped.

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

These checks cover destinations reached on at least one side. Operations
omitted from both plans are outside this comparison. Preserve the full
packaging records alongside the inventories.

## CI policies

| Option | Condition |
| --- | --- |
| `--fail-on-new` | A new confirmed consumer or an additional delivered file. A move alone passes. |
| `--forbid-provider REPO` | A verified chain in the candidate includes this exact repository. Repeat for more repositories. A file with only byte matches lacks the required provider evidence. |
| `--require-complete` | Require full evidence even when no inclusion or provider rule is set. |

With no rules, valid partial reports are available for inspection and exit
0. Each policy requires complete evidence. Success exits 0, confirmed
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
The SDK copy stays unchanged. Press `g` in interactive review to find
the affected side, output and path.

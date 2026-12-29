# Reuse saved SBOM reports

Add `--index DB` when repeatedly searching the same set of local reports.
The first successful query creates a private SQLite file. Supply the same
reports or bundles on later runs. Each invocation defines its entire input
set. Omit the flag for a direct search. Both paths produce the same result
format and use the same evidence rules.

## Try it

Use the [three-image release exercise](release-scope.md) in its original
working directory. Keep the database **outside** the release directories.

```sh
search_indexed() {
    bst-sbom --release-scope scope.json --bundle base base-dir \
      --bundle sdk sdk-dir --bundle product product-dir --json "$@"
}
search_indexed --output base:img > direct.json
search_indexed --index scope.db --index-stats --output base:img > cold.json
search_indexed --index scope.db --index-stats --output base:img > warm.json
cmp direct.json cold.json
cmp direct.json warm.json
search_indexed --index scope.db --output product:img --destination /recovery/sdk.tar
```

The same option works with [packaging plans](assembly.md), single-release
[containment](containment.md) and independent image reports. With
[`--compare-releases`](release-review.md#required-destinations), both
sides use one transaction. Equal aliases can identify different reports.
Keep the database outside every bundle on both sides. The commands
reread the plans and expectations on every run.

```sh
bst-sbom --containment base-dir --contents-of img --index base.db
bst-sbom --report base image1.json --report sdk image2.json \
  --file /vendor/base.tar --index images.db --index-stats
```

`--index-stats` prints a JSON object on stderr after commit. Stdout stays
available for the answer. With hints enabled, other diagnostics can also
appear on stderr.

| Counter | Meaning |
| --- | --- |
| `imported` | Newly decoded, validated and indexed reports |
| `reused` | Report reads served by a matching digest and reader version, including repeats within this run |
| `removed` | Retired report records, with their file references removed in the same transaction |
| `postings` | Indexed file rows returned to the search logic, excluding index construction and SQLite's internal work |

## What changes on a warm query

The reader still checks the supplied manifests, scope pins and exact report
bytes. Only a matching SHA-256 and reader version can skip decoding and
validation. Changing one report reimports that report. Repeated output IDs
in different bundles and multiple producers of the same bytes remain
distinct. Import resolution and traversal use the current inputs every time.
Missing or stale evidence cannot be recovered from a previous run.

[Tool and snapshot declarations](release-review.md#declared-build-metadata)
are read from each pinned manifest on every query. A compiler change can
therefore appear with zero imported inventories. The stored inventory
format and its reader version are unchanged. Existing indexes need no migration.

For simple inventories the lookup uses file paths and SHA-256 digests.
For containment it also retains opaque archive boundaries, candidate child
archives and the requested destination. This preserves original file
indices, ordering, gaps and alternative producers. Reports with linker
or loader evidence, assembly plans and explicit nested scans use full
per-image file projections where needed. The index does not cache private
journals or packaging plans.

A report-only query needs no original tar files. An explicit
`--scan-nested --artifact` request reads and verifies the supplied archive
on every run. A control comparison also reads its control tar. New image
scans with `--image` and release publication use the direct validators.

## Limits and lifecycle

- Check `coverage.complete`, gaps and `coverage.limits` in release search
  and containment. The entry limit counts logical inventory entries even
  on a warm hit. Both modes apply the same depth, path and expansion
  limits. The timeout is cooperative. Disk I/O, input validation and
  building the cache can add time. Time-limited runs may reach different
  points before their deadlines.
- Saved `--report` searches expose the document and aggregate byte ceilings
  in `limits` and preserve per-image coverage. Repeated file reads consume
  the ordinary byte budget even on cache hits.
- Use one database per working set. The latest successful selection replaces
  old occurrences. Containment and scope searches share the release set.
  Standalone reports have a separate set. An incomplete but valid release
  search updates the set to its currently available reports. SQLite can
  reuse freed space without shrinking the database.
- Updates are transactional. Ctrl-C during import rolls back the transaction
  and exits 130. Invalid queries exit 2. Retry if another writer holds the
  database. If the index is damaged or incompatible, choose a new path or
  delete the disposable database after all users have closed it.
- Treat the database as trusted, private local state. It contains paths and
  analysis metadata. Never use a database supplied by a publisher as an
  evidence source. Rebuild from saved reports or bundles when in doubt.
  The index is independent of BuildStream's CAS.

See [measured tradeoffs](../benchmarks/sbom-index.md) for cold and warm runs.

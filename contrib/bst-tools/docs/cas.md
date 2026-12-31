# bst-cas

See [artifact access](artifacts.md) for shared provider selection, local-only
reads and checkout behavior.

## Explore retained packages

Run this on the worker that holds the cache. No project, target or prior
`index-cache` run is needed. The default report ranks 20 packages by the
extra distinct file data retained across their variants.

```sh
bst-cas explore
bst-cas explore --sort keys --top 30
bst-cas explore '*llvm*' --scope buildtree --sort bytes
bst-cas explore --scope files --sort exclusive --all
```

A package is the project and normalized element name in
`artifacts/refs/project/element/key`. The optional case-sensitive glob
filters these names after accounting for sharing across the whole cache.
Use `--refs-directory` to select another local refs root.

| Column | Meaning |
| --- | --- |
| REFS | Readable references with a selected tree. Strong and weak names may point to the same artifact |
| KEYS | Distinct strong keys in artifact metadata. The JSON includes `strong_keys` and counts missing ones in `unkeyed_refs` |
| VARIANTS | Distinct combinations of the selected root tree digests. Several keys can share one variant |
| TOTAL | Bytes of distinct regular-file blobs across all variants of this package |
| EXCLUSIVE | Bytes referenced only by this package among the selected trees in this scan |
| EXTRA | TOTAL minus the distinct bytes in the largest single variant |

`--sort` accepts `refs`, `keys`, `variants`, `bytes`, `exclusive` or
`extra`. If two 10 GiB variants share 8 GiB, TOTAL is 12 GiB and EXTRA
is 2 GiB. If another package uses the same blobs, removing a variant may
free less space or none at all. The global total counts each digest once.
Package totals overlap and must not be summed.

The default `--scope all` includes installed files and saved build trees.
Use `--scope files` or `--scope buildtree` to isolate either category.
The scan counts readable trees even for failed builds. It excludes logs,
sources, sandbox roots, orphaned blobs, directory metadata, symlinks and
disk allocation overhead. Use filesystem metrics separately for quota
investigations. Scanning many trees can take time and temporary SQLite
space. Each distinct tree inventory is loaded once per scan. A shared
file with the same hash and size is probed on first use and once more
at the end, regardless of its names or the number of trees using it.

### Compare before and after a build

To see if LLVM changed under a retained strong key, save a private
inventory before building. Use a fresh filename for each observation.

```sh
bst-cas explore --inventory before.jsonl
# Run the build on this worker.
bst-cas explore --compare before.jsonl --inventory after.jsonl --all
```

Each command scans the live cache. The second command compares the scan
against `before.jsonl` and also saves it for the next comparison. Add
`--json` for the usual machine-readable summary. The private file includes
**all refs** even if you use `--top` or a glob such as `'*llvm*'`. Other
packages can affect which of LLVM's bytes are shared. The glob and limit
apply independently to current packages and changes. The global byte
delta covers the entire scan.

To find releases that declared one of those trees, use
[`bst-sbom --cas-variant`](release-scope.md#follow-a-cached-variant)
with the private inventory or observation, the exact package and full strong key,
and the publisher's repository and qualified element. Compare the
same key against both captures to investigate a changed files root.

For example, suppose LLVM shares a three-byte file with lib. A replacement
under the same key makes LLVM share tool's three-byte file instead.
The global total stays at six bytes. The comparison reports one changed
key for LLVM, three more exclusive bytes for lib and three fewer for tool.
A changed root can reflect directory metadata such as permissions, even
when regular-file contents have the same size.

| Comparison field | How to interpret it |
| --- | --- |
| `changed_keys` | Retained strong keys whose set of selected root pairs changed. `changed_key_examples` lists up to three full keys. |
| `files_changed_keys`, `buildtree_changed_keys` | Keys whose installed or build-tree root sets changed. These categories can overlap. |
| `buildtree_only_keys` | The build-tree set changed while the installed root set stayed the same. |
| `pairing_only_keys` | Both root sets stayed the same, but the pairings under a key changed. |
| `same_output_keys` | New keys for which every observed installed root already occurred in this package. A missing root cannot establish a match. |
| `added_refs`, `lost_refs`, `rebound_refs` | Ref names added, removed or assigned a different key or selected root pair. Losing one alias can leave its strong key present. |
| `exclusive_bytes_delta` | Signed change in bytes used only by this package. A change at constant package size indicates a change in sharing. |

Use the same CAS path, refs path and `--scope` on both scans. A metric
requiring an unselected tree type is `null`. Inventories include refs
with no selected tree, so presence and key counts in detailed comparisons
can include entries omitted from the size ranking. Unkeyed refs contribute
to ref changes and never create a synthetic strong key. Counts describe
observed metadata. They cannot establish that a local rebuild took place.

A complete, unfiltered `bst-cas explore --all --json` report (up to 64 MiB)
also works with `--compare`. It supports byte and key comparisons, including
exclusive bytes when recorded. It lacks per-key bindings, so
`comparison.bindings_available` is false and the detailed counts are absent.
Changes are ranked by absolute byte delta, with the package name breaking ties.

**Check the exit code before saving the next baseline.** An unreadable
ref, a missing object or a detected change to metadata makes the scan
incomplete (exit 2). Readable rows remain available for inspection.
JSON has `complete: false` and `comparison: null` when a comparison was
requested. The tool rejects incomplete baselines. Retry during a quiet
interval, keeping the last complete baseline until the retry succeeds.
A ref with no tree in the requested scope is counted in `without_tree`.

The reader checks the opened metadata file against the directory entry
and checks it again after reading. It records device, inode, mode, size,
mtime and ctime. After calculating package sizes, it reopens the refs root
and checks the names and identities of files and directories again.
This includes packages hidden by the glob or ranking limit because their
contents affect sharing. Symlinks at the root or within it are rejected.

After metadata reconciliation the reader rechecks each distinct file
and directory. If GC removed an object, every affected ref contributes
a diagnostic. The explorer drops those refs and recalculates totals and
exclusive bytes for surviving variants. A temporary SQLite table tracks
which trees depend on each object. Its page cache target is 4 MiB and
its database limit is 1 GiB. Exhausting it aborts the scan. No positive
presence result is carried into the next scan.

The two passes do not freeze a live cache. A change before the first
observation, after the last check of a path or between checks with no
visible identity change can escape detection. CAS objects can also be
collected after their final check. Use a quiet worker for
comparisons that need a consistent baseline.

Each metadata scan uses a separate temporary SQLite database outside the
shared index. Each pass accepts up to 1,000,000 entries, 256 directory
levels and 256 MiB of encoded relative paths in total. Exceeding a limit
makes the result incomplete. The report includes the first 64 diagnostics
(up to 1,024 characters per path and message) and counts any omitted ones.

Look for a package gaining many keys and bytes while others lose keys.
Confirm repeated local builds and pulls with
[bst-cache-audit](../README.md#auditing-cache-efficiency), using paired
pre-build graph snapshots and logs. A key can also disappear after manual
cleanup. Counts of retained keys cannot establish hit frequency, eviction
cause or how often a single key was rebuilt.

### Private inventory format

`--inventory FILE` creates a new file with mode 0600 outside the CAS
and refs directories. An incomplete scan publishes no inventory. The
writer never overwrites an existing path. Keep inventories private because
they identify local paths, projects, aliases, keys and content.

Version 1 uses newline-terminated JSON records. The header has
`query: "cas-inventory"`, `format_version: 1`, both paths and the scope.
Each `package` record names a project/normalized element and its total
and exclusive bytes. Its following `ref` records each carry one alias,
a nullable `strong_key` and `files` and `buildtree` roots as `HASH/SIZE`.
A null root is absent within the selected scope or outside that scope.
The final `end` record confirms completion, package and ref counts and
global unique bytes. The limits are 16 KiB per record, 128 MiB per file
and 200,000 refs per inventory. The comparison keeps both binding maps
in memory. Regular scans retain each selected ref, strong key and a pair
of local tree numbers until final validation. The metadata scan limits
above apply to these refs.

## Rank cache turnover offline

Run one capture per sampling point on the worker. Use a stable worker
name and a positive sequence number. Advance the number for each planned
sample, including failed or missed scans. Keep the same CAS, refs root
and scope. For example, capture before and after each of two builds.

```sh
bst-cas explore --worker linux-01 --sequence 1 --observation 01.jsonl
# Run the first build.
bst-cas explore --worker linux-01 --sequence 2 --observation 02.jsonl
# Run the second build.
bst-cas explore --worker linux-01 --sequence 3 --observation 03.jsonl
```

Copy the observations to a private directory on any machine with the
tools installed. Replay takes files in the supplied order and needs no
project, BuildStream, CAS or shared index.

```sh
bst-cas turnover 01.jsonl 02.jsonl 03.jsonl --sort new --top 10
bst-cas turnover 01.jsonl 02.jsonl 03.jsonl --sort changed --top 10
bst-cas turnover 01.jsonl 02.jsonl 03.jsonl --sort incoming
bst-cas turnover 01.jsonl 02.jsonl 03.jsonl --sort present --top 30
bst-cas turnover 01.jsonl 02.jsonl 03.jsonl --pattern '*llvm*' --all --json
```

| Sort | What the row measures |
| --- | --- |
| `incoming` (default) | Sum of distinct file bytes gained by this package across known transitions. The first capture supplies the baseline. |
| `new` | Incoming file bytes absent from the previous observation across all packages. Ties use the package name. |
| `changed` | Sum of retained strong keys with changed root pairs across adjacent observations. The same key can change more than once. |
| `present` | Captures with a selected files or build tree divided by the number of supplied captures. |
| `keys` | Distinct known strong keys seen for this package across all captures. Multiple aliases can share one key. |
| `exclusive` | Largest number of file bytes owned only by this package in any one capture. |

### Investigate a changed tree

If `bin/tool` becomes executable while its bytes stay identical, the
files-root Directory digest changes. For a retained key, `changed_keys`
and `files_changed_keys` both increase by one even if `new_bytes` is zero.
An alias reassigned to another key can raise `rebound_refs` alone.

Read the [binding counters](#compare-before-and-after-a-build) in each
package delta and in the whole interval. Global counts sum package
changes before ranking or filtering. Only the package delta can contain
`changed_key_examples`, up to three full retained keys. Unkeyed refs
contribute to alias counts only for this comparison. Unselected tree
kinds remain null. A gap has no delta.

Pass either endpoint file and one of its full keys to the
[release selector](release-scope.md#follow-a-cached-variant). Check
`cas_variant.observation.id` against the matching `observations[].id`.
This keeps a release query tied to the same scan even if the worker has
since replaced a ref.

### Interpret file arrivals

For example, LLVM changing from a 3 GiB file A to a different 3 GiB
file B and back to A has zero net growth and 6 GiB incoming. If another
package retained A throughout, the cache gained only B on the first
transition. Global figures deduplicate across packages before display
filters. A package gaining a blob already stored elsewhere adds zero
global bytes. Avoid adding up package totals.

For each package, `incoming_bytes` includes three categories. A file
counts once per package even when paths, keys or aliases overlap.

| Column | JSON | Meaning |
| --- | --- | --- |
| NEW SOLE | `new_sole_bytes` | Absent from the previous sample and now referenced by this package alone |
| NEW SHARED | `new_shared_bytes` | Absent from the previous sample and now referenced by multiple packages |
| ALREADY | `already_present_bytes` | Newly referenced by this package but visible somewhere in the previous sample, even if the previous owner disappeared |

`new_bytes` adds the first two columns. For example, suppose LLVM and
Clang both gain the same 10 MiB file and each also gains 20 MiB of
already visible files. Each row shows 30 MiB incoming and 10 MiB new
shared. The global increase from arrivals is 10 MiB. Filtering to LLVM
leaves that file shared. A file that disappears and later returns can
count as new again relative to the preceding sample.

For each pair, `intervals[].delta` gives the global change. Each row's
`deltas` follows the same order. Added, lost and retained bytes compare
distinct file sets. Keys and alias names are counted within each package.
A returning key is an arrival previously seen in the same uninterrupted
sequence. Losing one alias can leave all keys and bytes intact. Refs
without a selected tree are excluded. A selected ref without a strong
key contributes bytes and presence and increments `unkeyed_refs`.

With only 01 and 03, the report shows one missed observation. Both
deltas for that pair are null and all arrival totals are unknown. A gap
resets key-return history. With some known intervals the arrival totals
cover those intervals alone. Do not renumber captures to close a gap.
The tool cannot detect skipped sampling when numbers are consecutive.
It rejects duplicate IDs, repeated or descending sequence numbers,
overlapping capture windows and changes of worker, paths or scope.

Treat large incoming bytes as a lead. Check build logs for rebuilds and
pulls, and quota or cleanup logs for evictions. A disappearance can
also result from manual cleanup. No background job runs or removes data.

### Private observation format

`--observation` publishes a new mode-0600 JSONL file outside CAS and
refs only after a complete scan. Display filters do not limit the export.
Keep these files private. They contain paths, worker identity, keys and
content digests. The smaller `--inventory` format for `explore --compare`
lacks the file membership needed for turnover.

A `cas-observation` v1 header includes the identity, sequence and Unix
nanoseconds at scan start and final validation. Each `tree` record precedes
zero or more chunks of up to 128 distinct file hashes with sizes. Ref
records bind each selected alias and optional strong key to its files and
build tree roots. The complete footer contains counts, unique bytes and
an ID computed as SHA-256 over preceding canonical JSON lines. It detects
accidental changes. Use observations from trusted workers.

Replay streams 2–1,024 captures with limits of 16 KiB per record, 1 GiB
per file and 8 GiB per series. Temporary SQLite space scales with the
two adjacent file and ref sets, distinct hashes, key history and package deltas.
The binding comparison groups at most 200,000 aliases per package per endpoint.
One capture may expand to 20 million package/tree/file memberships before
deduplication. Use `--top` or `--pattern` to keep displayed packages times
intervals at or below 50,000. Invalid inputs fail with exit 2. A reported
gap is a successful replay with explicitly unknown deltas.

## Relate growth to later build time

Use `bst-cache-audit --pressure` to investigate which packages grew while
other keys disappeared and how much time later builds of those keys took.
`bst-review --pressure` opens the same evidence in the terminal. Both
read saved files offline. Keep the manifest, observations, snapshots,
logs and JSON reports private.

### Capture a series

Set `logging.key-length` to `64` in the worker's BuildStream user
configuration. Use one worker and consistent BuildStream, plugin and
project settings. Capture the graph **before** each build and use a
separate main log per invocation. Take a new observation after the build.
The following example uses project `p` and target `image.bst`.

```sh
mkdir -p runs
bst-cas explore --worker linux-01 --sequence 1 --observation runs/01.jsonl
bst-snapshot image.bst --cache-state -o runs/pre1.json
bst --strict --log-file runs/build1.log build --deps run image.bst
bst-cas explore --worker linux-01 --sequence 2 --observation runs/02.jsonl
# Switch to the next revision or target on this worker.
bst-snapshot image.bst --cache-state -o runs/pre2.json
bst --strict --log-file runs/build2.log build --deps run image.bst
bst-cas explore --worker linux-01 --sequence 3 --observation runs/03.jsonl
```

Save the following as `runs/pressure.json`, adjusting the mapping to
your project. Each property in `artifacts` is the exact qualified
element name from the snapshot and scheduler. The value is the exact
`project/normalized-element` from the worker's artifact refs. Here
`sdk.bst` is a junction into a project named `sdk`.

```json
{
  "format_version": 1,
  "worker": "linux-01",
  "project": "p",
  "observations": ["01.jsonl", "02.jsonl", "03.jsonl"],
  "artifacts": {
    "toolchain/llvm.bst": "p/toolchain-llvm",
    "clang.bst": "p/clang",
    "sdk.bst:lib.bst": "sdk/lib"
  },
  "runs": [
    {"from_sequence": 1, "to_sequence": 2, "snapshot": "pre1.json", "log": "build1.log"},
    {"from_sequence": 2, "to_sequence": 3, "snapshot": "pre2.json", "log": "build2.log"}
  ]
}
```

Paths resolve relative to the manifest. The worker applies to every run.
You supply the correspondence between logs and sampling windows. A main
log alone cannot establish its worker or absolute capture time. List runs
oldest first. Bind every consecutive pair to at least one run. Multiple
runs can share a pair. Leave gaps unbound. The normal duplicate-log checks
apply. Use a separate manifest for a shorter window.

```sh
bst-cache-audit --pressure runs/pressure.json --top 10
bst-cache-audit --pressure runs/pressure.json --json > runs/report.json
bst-review --pressure runs/pressure.json --pattern '*llvm*' --top 5
```

Review starts on the run list. Select the interval where you saw growth.
The details include each growing package, lost keys, and any later job
that restored a key. Press `0` for jobs, `u` for uncertain matches and
`Enter` for the graph comparison. The normal audit and its repeat ranking
describe raw scheduler evidence. Use `pressure.summary` for confirmed
costs, especially when keys are abbreviated.

### Read the evidence

Start with `pressure.ranking.rows`. Packages are ordered by `new_bytes`
over the known intervals. Check `present` against the observation count,
`distinct_keys` for different strong keys, and `lost_keys` for losses of
this package's own keys. An equal-size file replacement can rank highly
even when the package has zero net growth.

Both commands show ten packages by default. `--pattern` is a case-sensitive
`project/element` glob for this ranking. `--top` limits each ranking in
the audit, including its separate repeated-job list. `bst-cache-audit --all`
requests all matching rows within the display limit. Neither option
changes interval evidence, the summary, or how shared owners are counted.

For a ranked package, follow `arrivals[].to_sequence` to the matching
interval. The arrival's `events` give its verified job IDs. To inspect
later work, look up `losses` for **other** packages in that interval.
Each confirmed return links to a job through `event`. The row sums
`other_lost_keys` and `other_rebuild_seconds` only for intervals where
the ranked package gained new content. Arrival details include transfers
of existing content for comparison.

`pressure.summary.new_bytes` counts each new digest once per known
interval. `new_rebuilds` and `new_rebuild_seconds` count each confirmed
later build once if another package gained new content at the loss.
The existing `rebuilds` and `rebuild_seconds` use positive net package
growth. These two groups can overlap. A 17-second rebuild may appear in
two package rows and contribute only 17 seconds to each applicable summary.

- `pressure.intervals` identifies each pair by sequence numbers and full
  observation IDs. A job ID such as `3.1` means the first successful job
  in run 3, using one-based positions in the report's `runs[].jobs`.
  Each run points back to its snapshot and log.
- `growth` lists packages whose distinct file bytes increased. A new
  LLVM key with an identical tree can record build work with zero
  growth. `events` links successful jobs for the package with strong
  keys present at the end of the interval. This does not identify which
  writer put a particular blob in storage.
- `losses` lists keys that disappeared in this same interval. A shared
  blob may still be present. For each grower, use the losses from other
  packages only. If LLVM and Clang grew together and a missing library
  was later rebuilt in 17 seconds, both rows can show 17 seconds under
  `other_rebuild_seconds`. The summary counts the job once.
- A loss closes on its first observed return. A matching successful
  build supplies `rebuild_seconds`. A pull, unverified return or absent
  return leaves it null. A gap breaks the link. Losses during cleanup
  with no other growth remain visible outside the growth total.
- The pressure summary separates first builds, builds of different keys,
  same-key repeats and pulls. These durations sum job time, including
  parallel jobs. The later rebuild total overlaps the build total.
  Neither total measures wall-clock savings.

Confirmation requires matching project, version, strict mode, options
and plugin fingerprint, an unambiguous artifact mapping and a full key
matching the snapshot, successful job and closing observation. A missing
fingerprint can occur when `bst-snapshot` cannot inspect the plugins of
an external `bst`. Multiple successes for the same element in one
interval, normalization collisions, missing mappings, partial keys and
contradictory cached build states remain uncertain. A ref without a key
can interrupt attribution for its own package.

The report describes sampled presence and observed work. Cache hits and
the cause of removal remain unknown. Check independent worker cleanup
and quota logs before attributing an eviction to LLVM. The replay uses
the [observation limits](#private-observation-format) and caps pressure
evidence at 100,000 arrival, key-change and unkeyed package records.
Split large series at a shared endpoint if needed.

## Index the local artifact cache

```sh
bst-cas index-cache
bst-cas stats
bst-cas find 'libc++*'
```

No target or project is needed. Cache discovery follows the same configuration
rules as the other commands. `index-cache` reads BuildStream 2 artifact metadata
from `<cachedir>/artifacts/refs` and indexes each unique `files` Directory tree.
Strong/weak keys and artifacts sharing a tree are deduplicated. Re-running the
command reuses validated indexed trees. Neither the metadata nor CAS is modified;
there is no build, checkout or network access.

Text output lists the CAS, refs and SQLite paths, counts and errors. `--json`
returns structured results. Missing/corrupt trees or metadata cause exit 2 and
`complete: false`, while successfully indexed trees remain searchable. Empty
refs directories complete successfully with zero counts; a missing refs
directory is an error. Metadata without a files tree is counted separately.
The [same metadata checks](#compare-before-and-after-a-build) apply to
`index-cache` and to each metadata root used by cached source search.
Artifact and source scans have independent manifests. Retry after any
concurrent cache cleanup finishes.

For a nonstandard layout:

```sh
bst-cas --cas-directory /cache/cas index-cache --refs-directory /cache/artifacts/refs
```

This indexes artifact **file inventories**, not build trees, sources, orphaned
CAS blobs or file contents. It does not delete old index records; metadata-only
search can still contain previously indexed trees no longer in CAS. It does not
infer current project owners from historical artifact references.

## Search without configuring CAS paths

```sh
# File owners and dependency paths, using CAS automatically.
bst-cas blame /usr/lib/libc++.so product.bst
bst-cas blame --duplicates --glob '/usr/lib/**' product.bst

# Search artifact contents (defaults to --in artifacts).
bst-cas grep 'needle' product.bst

# Inspect ELF dependencies using CAS.
bst-cas elf product.bst --path /usr/bin/app --json
```

The [compatibility aliases](cli.md#migrating-bst-cas-commands) share the
`bst-blame`, `bst-grep` and `bst-elf` handlers in process. They preserve command
output and exit status. Automatic discovery uses the following precedence.

1. `--cas-directory DIR` after the subcommand, then the global value before it.
2. `BST_CAS_DIRECTORY`.
3. `cachedir` in `$XDG_CONFIG_HOME/buildstream2.conf`, falling back to
   `buildstream.conf` only if the versioned file does not exist; CAS is `cachedir/cas`.
4. `$XDG_CACHE_HOME/buildstream/cas` (XDG defaults apply when unset or empty).

Configuration paths support `~` and environment variables. Invalid configuration
is an error, not a silent fallback to another cache. If you run BuildStream with
an explicit non-default `--config` file, supply `--cas-directory` for that cache.
Local CAS queries do not build, pull artifacts or modify the BuildStream cache.
`--cas-index` is optional: the derived SQLite index uses its existing default.
Place tool options after the subcommand. Use `--json` on either side to
select one document for index operations and ELF, or JSON Lines for grep,
blame and project-scoped find.

Automatic discovery also applies to `bst-cas explore/index/find/stats/prune` and
`bst-grep --in artifacts`. `bst-cas find NAME` searches **previously indexed metadata only**.
Pass targets to search project artifacts without pre-indexing:

```sh
bst-cas find libc++.so product.bst
bst-cas find 'libc++*' product.bst --deps run
bst-cas find libc++.so product.bst -C /path/to/project --option arch x86-64
bst-cas find libc++.so                  # Previously indexed trees only
bst-cas find libc++.so --json           # Explicit machine-readable output
bst-cas stats                          # Actual CAS/index paths and index counts
```

A name without `/` matches that basename in any directory (case-sensitive glob).
A path with `/` is matched relative to the artifact root; a leading `/` is optional.
Live searches use `bst-blame` and show owners and dependency paths. `--digest`
is available only for indexed metadata searches. A complete search with no
matches exits 1; errors/incomplete live searches exit 2.

Built-in commands now print readable text by default; use `--json` before the
subcommand or after a built-in subcommand for the versioned JSON format.
`stats` counts **derived SQLite index** trees/analyses, not all BuildStream CAS
objects. Zero counts do not mean the CAS is empty. Check the displayed paths;
use a live target search to populate the index. Cached metadata search does not
verify whether its recorded objects still exist in CAS.


Shared, persistent inventories and per-file analyses for local BuildStream CAS.
The `cas` extra enables local reads in `bst-blame`, `bst-elf`, `bst-grep`
and `bst-du`. The examples below also use the `elf` extra.

## Install and use

```sh
python -m pip install './contrib/bst-tools[cas,elf]'

# Use the actual local BuildStream cachedir + /cas. This example is the default.
export BST_CAS_DIRECTORY="${XDG_CACHE_HOME:-$HOME/.cache}/buildstream/cas"
# Optional: default is XDG_CACHE_HOME/bst-cas/index.sqlite3.
export BST_CAS_INDEX=/path/to/derived-index.sqlite3

bst-blame /usr/lib/libc++.so product.bst --compare-content --json
bst-elf product.bst --path /usr/bin/app --json --check
bst-du product.bst --format json
bst-grep --in artifacts --deps run -g '*.h' pthread product.bst
bst-cas stats
```

Each consumer also accepts `--cas-directory DIR --cas-index FILE`. CAS mode is
enabled by `--cas`, a compatibility alias, the directory flag or
`BST_CAS_DIRECTORY`. Artifact search in `bst-grep` uses CAS by default. The SQLite file path
alone does not enable it. The pipx installer includes CAS support by default.

Discovery reads BuildStream 2 user configuration without importing private
BuildStream Python APIs, even when `bst` runs in a separate environment. Public
`bst show --format '%{artifact-cas-digest}'` supplies the files-tree digest; an
unmodified BuildStream 2.8 works. This adapter reads BuildStream's local
`cas/objects/HH/HASH` layout and a wire-compatible projection of REAPI v2
Directory metadata. Future layout/hash changes require an adapter update.

## Cache semantics

- Tree inventories are keyed by SHA-256 **hash and size**, rather than element
  names, paths, options or cache keys. Different owners of identical trees share
  one record. Ownership and dependency paths are supplied by the current graph.
- Live full keys and digests are checked before and after each bounded batch
  of up to 64 artifacts (24 KiB target argument budget). Identical tree digests
  share one inventory per batch, preserving separate owner records. After
  the second identity query the batch rechecks shared objects before
  yielding any manifests. A lost object invalidates every affected owner.
  A graph-wide atomic snapshot is not claimed.
- ELF metadata is keyed by the file digest and a versioned parser namespace,
  including the pyelftools version. Changed trees can reuse unchanged files.
  Loader resolution is rerun for each selected graph and search profile.
- Cold reads verify Directory checksums. Warm reads verify directory presence
  and checksums when their filesystem signature changes, and check file presence
  and sizes. Analysis/content reads also verify file checksums, with verification
  reused only for the same device, inode, size, mtime and ctime in the same CAS.
- Index statistics count operations during this index session. The
  `directory_verifications` counter includes Directory decoding and
  validation, `file_probes` counts attempted type and size checks, and
  `file_reads` counts content stream accesses, header reads and checksum
  revalidation on cached analysis hits. An unchanged analysis hit adds
  no file read. These counters do not count individual OS read calls.
- Missing, malformed, mutated or garbage-collected objects produce incomplete
  coverage/errors. A cached inventory never stands in for a missing local tree.
  Objects are not pinned: concurrent CAS garbage collection may require a retry.
- SQLite WAL supports concurrent readers/writers. Only complete inventories and
  successful analyses are inserted, using atomic statements; parser errors and
  interrupted reads do not create successful analysis records. Derived JSON
  records have checksums and the database schema is versioned.

No tar checkout, extraction, artifact integration, target execution, remote pull,
CAS writes or artifact deletion is performed in this mode. Missing artifacts
must first be pulled with BuildStream. Remote storage-service configurations
need a populated local CAS; the index does not query remote services.

The index contains metadata and ELF analyses, **not** a second copy of file
contents, a CAS garbage collector, a physical-disk accounting tool, or a staging
winner. It does not preserve source YAML provenance. Node properties, Unix mode
and timestamps beyond the executable flag are not interpreted by this adapter.
Hardlinks in exported tar archives are represented by their independent logical
file paths in CAS. ELF records have `mode: null` and a separate `executable`
flag in CAS mode, rather than inventing Unix permission bits. Names containing
NUL or line breaks are rejected explicitly.

## Private index ownership

CAS indexes use SQLite application ID `BSTC` and schema version 2.
On first open, an empty file is initialized. An untagged v1 file with
the exact original CAS layout is upgraded in one transaction, retaining
verified objects, inventories and analyses. Use separate files for
`bst-cas --cas-index` and `bst-sbom --index` (application ID `BSTI`).
The tools check the application ID, version and complete schema before
writing. CAS also checks the local objects directory before creating
the index and rechecks ownership before pruning.

If either tool rejects a foreign, mixed, linked or unrecognized database,
keep it intact. Select a fresh path for the derived index. Rebuild CAS
inventories with `bst-cas index-cache --cas-index /path/to/new.sqlite3`
or replay the original SBOM inputs with a new `--index`. Never clear an
unrecognized database or edit its application ID to force an upgrade.

## Consumer behavior

`bst-blame` uses the inventory for file ownership, overlaps, sizes, executable
flags and symlink targets. `--compare-content` verifies the corresponding CAS
bodies; `--diff` reads bounded text from them. Neither needs artifact tar export.

`bst-elf` caches static ELF parsing, including NEEDED, SONAME, RPATH and RUNPATH.
File/size limits still apply to cached results. Non-ELF results are cached too;
oversized files receive only an uncached ELF-magic check. Resolution semantics,
ambiguities and existing `--check`/coverage exit statuses are unchanged.

`bst-du` uses inventory sizes and SHA-256 file digests. Logical per-path,
closure, root-exclusive and content-unique metrics retain their meanings. File
bodies are not rehashed for size accounting. Offline archive modes continue to
read the specified archives.

`bst-grep --in artifacts` searches current selected artifact files using the
existing ripgrep options and JSON Lines output. It copies verified regular files
to a private temporary tree, preserves relative paths and hidden files, and omits
target symlinks. Matches retain element ownership and `origin: cas:HASH/SIZE`.
Stack/junction elements are skipped. Searches still read file contents each time;
there is no persistent full-text index. `--in sources` searches current sources
and open workspaces directly, and `--in config` reads current resolved values;
neither is cached under an artifact digest.

CAS statistics are included in the consumers' JSON coverage/summary records.
Counters describe the current invocation; tree/analysis counts describe the
shared database. Console output stays compact.

## Headless index maintenance

```sh
digest=$(bst show --deps none --format '%{artifact-cas-digest}' app.bst)
bst-cas index "$digest"
bst-cas find '/usr/lib/*.so*'
bst-cas find '/usr/include/*' --digest "$digest"
bst-cas stats
bst-cas prune --older-than 30
```

These commands emit one versioned JSON document. `index` requires the local
objects to be present. `find` intentionally searches **indexed metadata only**:
its results are historical digest/path records, and do not assert current owners
or availability. Use `bst-blame` for live ownership. `prune` removes derived
records last accessed more than the specified number of days ago; zero removes
all existing derived records. It clears verification hints as well, and never
removes CAS blobs. Deleting the SQLite database, with all consumers stopped,
also safely resets the index. Unsupported/corrupt databases fail explicitly;
choose a fresh `--cas-index` path to rebuild.

Exit status: 0 success, 2 error/incomplete, 130 interrupted. Consumers retain
their own no-match, findings and budget exit statuses.

## Tests

```sh
python -m pip install './contrib/bst-tools[cas,elf,test,tui]'
python -m pytest -c contrib/bst-tools/pyproject.toml contrib/bst-tools/tests/cas
# Also needs bst/buildbox, gcc and ripgrep:
BST_CAS_TEST_LIVE=1 python -m pytest -c contrib/bst-tools/pyproject.toml contrib/bst-tools/tests/cas
```

Tests cover cross-owner reuse, digest changes, parser namespaces, checksum
failures, CAS garbage collection, safe path handling, concurrency, atomic
failure behavior, all four consumers and real BuildStream CAS artifacts.

## Batch query performance

All four consumers use the same bounded identity batches. A successful selection
of N artifacts normally needs `2 * ceil(N / 64)` identity queries, rather than
`2 * N`; long qualified names can lower the batch size. Failed queries are
bisected to retain unaffected owners. Nothing from a batch is published before
the second identity query. Shared trees are revalidated in later batches, so
concurrent CAS garbage collection still produces incomplete coverage.

`identity_queries` and `shared_tree_reuses` are reported in JSON statistics.
`hits`/`misses` count actual persistent tree loads, not repeated owners. A test
with 257 qualified owners uses 10 identity queries and five tree validations,
with distinct ownership preserved. This is an operation-count result, not a
wall-time promise for a particular project.

With the tool suite installed, measure the actual cold/warm derived index on
your project, including BuildStream startup and project loading:

```sh
python -m bst_tools.cas.benchmark -C /project --cas-directory /actual/cachedir/cas --deps run product.bst
```

The benchmark emits JSON for single-owner and batched modes and checks their
identities/inventory counts agree. It creates only temporary derived databases;
it does not flush OS/BuildStream caches, build targets, pull artifacts or modify
CAS. A live integration test also exercises this benchmark on real artifacts.

## Search all locally cached sources

```sh
bst-cas grep-sources 'pthread_create'
bst-cas grep-sources -F -i -g '*.{c,h}' --context 2 'needle'
bst-cas grep-sources --json 'needle'
# Equivalent direct invocation:
bst-grep --in cached-sources 'needle'
```

No project, target or pre-indexing is required. This reads BuildStream 2
`elementsources` and `source_protos` metadata beside the discovered CAS and
searches available source trees with ripgrep. It does not fetch sources or
search open workspaces, raw VCS mirrors, or source trees missing from CAS.
For a project's current sources/workspaces use `bst-grep PATTERN TARGET.bst`.

Results show `project/element::file:line:column:text` when an exact source-tree
digest matches the `sources` field in locally saved artifact metadata. All matching
owners are shown; strong/weak keys for the same owner are deduplicated. These are
historical **normalized artifact element names**, not necessarily original `.bst`
paths or junction-qualified current project names. No name is guessed from a
source key or a matching artifact output tree. When no association exists, output
shows `unknown-owner [digest-prefix]` instead of an absolute cache path.
JSON retains `source_ref` and `tree_digest`, and adds `elements`, `owners` (with
artifact refs) and `ownership`. Identical source trees are searched once. Regular files are copied into temporary
search directories; symlinks are omitted. CAS is read-only, while inventories
are saved in the derived index. Regex/glob validation happens before scanning.
Missing/corrupt trees produce errors and exit 2 while other matches remain visible;
exit 0 means matches, exit 1 means no matches in the successfully scanned cache.
Requires `bst-grep`, `bst-cas` and `rg`; project options and targets cannot be used
with `cached-sources`.

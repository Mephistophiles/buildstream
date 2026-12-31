# BuildStream tools

One `bst-tools` wheel installs 33 standalone commands for dependency graphs,
build traces, artifact contents, ownership, ELF dependencies and local cache
analysis. Python 3.10+ is required. Live project queries use
[`bst` on PATH or in the tools environment](docs/core.md#choosing-buildstream)
with the project's plugins. Offline graph and archive queries require neither.

See [CLI conventions and the bst-cas migration table](docs/cli.md) for shared
flags, output formats and supported legacy commands.

For scripts and CI, see the [public Python API, JSON schemas and exit
statuses](API.md). The [contract fixtures](tests/tree/contracts/cases.json)
include sample invocations and expected results.

See [artifact access](docs/artifacts.md) for a command-by-command guide to
local CAS, offline tar inputs and live checkout, including when a command can
fetch data. Compare local files with `bst-diff --cas one.bst two.bst`.

For Midnight Commander panels and live project bookmarks, see
[`bst-mc`](../mcplugin/README.md). The two tools install independently.

## Installation and quick start

From the repository root, choose the command for your environment.

```sh
./contrib/install-bst-tools.sh                 # Fresh pipx install including live tracing on Linux
./contrib/install-bst-tools.sh --migrate       # Switch from a bst-cas pipx installation
./contrib/install-bst-tools.sh --force         # Update bst-tools after git pull
```

See the [installation and rollback guide](docs/core.md) for `--headless`,
`--no-trace`, `--provenance`, the prebuilt static strace wheels and safe
handling of existing command links. Use [`--recover`](docs/core.md#updates-and-recovery)
after an interrupted update and [`--wheelhouse DIR`](docs/core.md#offline-installation)
on disconnected workers. The first default Linux install builds
the private tracer locally if no prebuilt wheel is supplied.

On Linux the default pipx installation includes BuildStream 2.8.2.
Run `bst-doctor` to see which version live commands select. Use
`BST_TOOLS_BST=private bst-snapshot app.bst` to select the included
version even when another `bst` is on PATH. No system Python install
of BuildStream is required. When upgrading with `--force`, the trace extra
supplies BuildStream even if a previous installation injected it separately.
Keep BuildStream itself out of the plugin profile.
For pip-origin plugins, preview a reviewed
[plugin profile](docs/core.md#project-plugin-profiles) with
`./contrib/install-bst-tools.sh --plugins FILE --dry-run`, then repeat
without `--dry-run`. On a trusted project, `bst-doctor --probe-project app.bst`
checks loading in both the selected engine and the recorder.

In a dedicated virtual environment, install from the same checkout.

```sh
python -m pip install ./contrib/bst-tools            # Base offline commands
python -m pip install './contrib/bst-tools[all]'     # Include live tracing and TUIs
bst-browse -C /path/to/project app.bst
```

## Commands

Each command includes examples in `--help` in the base environment.
See [next steps](docs/cli.md#finding-the-next-command) for contextual
hints after recording, replay, usage analysis, snapshot capture and SBOM queries.
Optional features
report the extra or external analyzer they need when invoked.

| Executable | Purpose |
| --- | --- |
| [`bst-print`](#headless-queries-and-inspection) | Print a scoped tree as text or JSON, optionally filtering by name |
| [`bst-browse`](#navigation) | Explore a tree with search, paths, reverse navigation and live inspection |
| [`bst-snapshot`](#snapshot-storage) | Capture a graph with optional inputs or convert an existing snapshot |
| [`bst-review`](#unified-review) | Review target dependencies, resolved inputs, cache keys, artifact files and [cache history](#reviewing-cache-history) |
| [`bst-lint`](#dependency-policies-for-ci) | Check graph policies in CI using a live project or snapshot |
| `bst-graph-diff` | Compare element attributes, declared edges and targets |
| `bst-closure-diff` | Compare dependency reachability and build/runtime roles per target |
| [`bst-key-explain`](#group-changes-by-candidate-cause) | Explain key changes by element or group them by candidate cause |
| `bst-rdeps` | Find direct or transitive consumers in the loaded graph |
| `bst-path` / `bst-paths` | Find a shortest path between two elements or one per requested target |
| `bst-chains` | Enumerate simple dependency chains between two elements |
| [`bst-why`](#why-a-dependency-is-present) | Show roles, shortest paths, introducing edges and captured YAML locations |
| [`bst-impact`](#impact-analysis-and-removal-simulation) | Find consumers, simulate removals and compare reachability and keys |
| [`bst-optimize`](#finding-expensive-dependencies) | Rank rebuild costs for one graph or a [snapshot series](#recurring-rebuild-costs) and simulate dependency edits |
| [`bst-doctor`](docs/doctor.md) | Check features, diagnose trace failures and save a private support report |
| [`bst-trace`](#tracing-local-builds) | Record build attempts, staged providers and optional local syscall observations, or replay a saved trace |
| [`bst-usage`](#reviewing-build-dependency-usage) | [Follow a trace](#after-bst-trace) from a file to its possible providers and review unobserved build inputs |
| [`bst-sbom`](#following-libraries-into-an-image) | Search shipped images and link evidence, publish [release manifests](docs/releases.md), export SPDX and check for new unresolved providers |
| [`bst-plan`](#planning-local-builds) | Estimate pending work and [analyze build time across runs](#analyzing-build-time-across-runs) |
| [`bst-cache-audit`](#auditing-cache-efficiency) | Measure pre-build availability, successful pulls and repeated builds across runs |
| [`bst-build-history`](#estimating-rebuild-time) | Collect successful job timings for rebuild and impact estimates |
| `bst-rebuild-select` | Select and order elements on paths from a target to a changed element |
| `bst-inputs` | Print effective configuration, variables, environment and public data |
| `bst-source-files` | Inspect source metadata, workspace files or a temporary checkout |
| `bst-artifact-files` | List or preview an element's artifact files |
| `bst-origin` | Query YAML input provenance and override history |
| `bst-du` | Measure artifact files and dependency closures |
| [`bst-cas`](docs/cas.md) | Index and query the local content-addressable store |
| [`bst-elf`](docs/elf.md) | Resolve ELF dependencies and identify providers |
| [`bst-blame`](docs/blame.md) | Find artifact owners and inspect overlaps |
| [`bst-grep`](docs/grep.md) | Search source trees, configuration and cached artifacts |
| [`bst-diff`](docs/diff.md) | Compare files, ABI and binary sizes in artifacts |

The supported Python interface remains `bst_tree.api` v1. The old `bst-tree`
dispatcher stays removed. See the [migration guide](MIGRATION.md).

See the [suite architecture review](ARCHITECTURE.md) and
[roadmap](roadmap.md#next-stages). The [SBOM guide](docs/sbom.md)
shows how to track three nested images today and which records are needed
to attribute them to repositories. See the [Linux tracing experiment](BUILD_TRACE.md)
for the limits of build observations.

Use `bst-print` in scripts and `bst-browse` in a terminal.
The print command keeps the existing `query: "tree"` JSON format and streams text
line by line. It accepts a snapshot on stdin. The browser needs both stdin and
stdout for the terminal, so pass a file for offline use.

Live `bst-print`, `bst-browse` and `bst-snapshot` require targets. `-C` defaults to the
current directory. Targets can be junction-qualified and live queries run in
strict mode. `bst-browse --snapshot` cannot be combined with targets, `-C`, or
project options.

```sh
bst-browse -C /path/to/project --option arch x86-64 app.bst sdk.bst:tools.bst
bst-snapshot -C /path/to/project app.bst -o before.json
# After changing the project:
bst-snapshot -C /path/to/project app.bst -o after.json
bst-graph-diff before.json after.json
bst-closure-diff before.json after.json --scope run --format json --check
bst-print --snapshot before.json --match llvm
bst-browse --snapshot before.json --scope build
```

## Snapshot storage

`bst-snapshot` writes plain JSON by default. `-o FILE` replaces a file atomically.
Its suffix selects the storage format unless you specify `--format`.

| Output | Format | Useful for |
| --- | --- | --- |
| `.json`, stdout or other names | `json` | Inspecting and exchanging snapshots with JSON tools |
| `.json.gz` or any `.gz` | `gzip` | Keeping a compact JSON document for full reads |
| `.bstsnap` | `packed` | Querying graphs or comparing long series with detailed YAML histories |

```sh
bst-snapshot -C /path/to/project app.bst --details --cache-state -o before.bstsnap
bst-snapshot --from-snapshot after.json -o after.json.gz
bst-closure-diff before.bstsnap after.json.gz --scope run
bst-snapshot --from-snapshot before.bstsnap -o before.json
bst-snapshot --from-snapshot after.json --format packed | bst-print --snapshot -
```

Conversion works offline and preserves the snapshot version, cache states,
resolved inputs and YAML history when present. To capture history on a live
project, use `--provenance --history` with the provenance backend. Snapshot
readers detect the format by content. Each headless comparison accepts `-`
for one input. Redirect binary output to a file or pipe. Reading a packed
file from a pipe requires temporary disk space for the compressed input.

A packed snapshot uses a ZIP directory to locate `graph.json`, `details.json`
(from snapshot version 2) and `provenance.jsonl` (version 3). The graph
stores `storage_version: 1` independently of the snapshot schema. Each history
line maps a group of elements to provenance records. The reader opens members
directly without extracting files. Commands such as `bst-path` and `bst-plan`
read only the graph. `bst-optimize --series` also reads resolved inputs.
Explanations with history and JSON reports embedding the full snapshot retain
the captured evidence. Plain and gzip JSON require parsing the entire document.

Packed queries validate the directory and the sections they read. To check
all sections, including unused YAML history, run
`bst-snapshot --from-snapshot before.bstsnap > /dev/null`.
See the [storage benchmarks](benchmarks/README.md#snapshot-storage) for
measurements and commands to compare formats on your own project.

### Snapshot read limits

Each input has independent limits. Set these environment variables to positive
decimal byte counts to override the defaults.

| Variable | Default | What counts |
| --- | ---: | --- |
| `BST_SNAPSHOT_MAX_BYTES` | 512 MiB | The decoded JSON document in UTF-8 bytes after decompression, or the sum of uncompressed packed sections requested by the query |
| `BST_SNAPSHOT_RECORD_BYTES` | 64 MiB | One packed provenance line, including its newline |
| `BST_SNAPSHOT_SPOOL_BYTES` | 512 MiB | Compressed packed input copied from a non-seekable stream to a temporary file |

For example, to convert a trusted gzip snapshot with up to 1 GiB of expanded JSON, run

```sh
BST_SNAPSHOT_MAX_BYTES=1073741824 bst-snapshot --from-snapshot large.json.gz -o large.bstsnap
```

A limit violation stops conversion with exit status 2 and leaves the destination
unchanged. Packed graph queries skip the history budget. JSON and gzip stream
directly from stdin without a temporary file. The limits measure input bytes.
Python objects and the ZIP directory can require additional memory.
Trace journals have separate limits of 64 MiB by default and 64 KiB per record.

## Navigation

Start `bst-browse` with `--scope all` (default), `run` or `build`. Use
`--timeout SECONDS` and `--output-limit BYTES` to adjust the per-command live
limits for graph loading and inspection. The defaults are 120 seconds and 32 MiB.

Arrow keys or `hjkl` navigate; Enter/Space toggle a branch. `/` searches all element
names, including collapsed branches. `n`/`N` visit matches on a shortest path
from the nearest loaded target. The path index is shared across searches in the
current scope. `Shift+S` cycles all/run/build
scope. Build scope includes direct build dependencies and their runtime closure,
with the target retained as a visual root. Each requested target starts its own
build traversal. For example, if both `image.bst` and `sdk.bst` are targets and
`image.bst` build-depends on `sdk.bst`, the SDK's own build-only tools are
visible under the SDK root. The image reaches only the SDK and its runtime
dependencies through that edge. This rule also applies to paths, reverse
queries, filtered trees and per-root sizes. `r` shows reverse dependencies of the
selected element with its direct consumers expanded and the element selected.
Deeper branches remain lazy; `r` again or Escape restores the previous tree, `w` shows one shortest path
from each applicable target, and `q` exits (cancelling a pending load).

Reverse dependencies are limited to the graph loaded from the requested targets
and the current scope. Opening `lib.bst` alone loads its dependencies, not every
consumer elsewhere in the project. Include the relevant top-level targets when
launching the browser (or creating a snapshot) to include those consumers. An
empty reverse view explicitly reports that no consumers exist in the loaded
scope.

Children are materialized only when expanded. Shared dependencies may be explored
under multiple parents. Reverse dependencies and paths refer to the selected scope.

Select an element and press `m` for its action menu. Highlighted `a` / `b` / `s`
keys and the menu footer show available actions; ↑/↓ and Enter also select an
action. You can use these shortcuts directly from the graph:

- `a`: browse the locally cached artifact's file tree with arrow keys or `hjkl`.
  Folders, file icons, highlighting, and sorting match the source browser.
  The selected file's full path, permissions, type, size, and symlink target are
  shown in the adjacent pane (`bst artifact list-contents`, plain and `--long`).
  Press Enter on a regular file to preview its contents in the adjacent pane.
  The first preview exports the artifact to a temporary tar archive using
  `bst artifact checkout --deps none --no-integrate --tar …`; further previews
  reuse that archive until the viewer closes. Files are read directly from the
  archive without extracting them. The initial export can take time and disk
  space for large artifacts; closing the viewer cancels it and removes the archive.
  Listing requires a locally cached artifact. Checkout may retrieve missing data
  through configured artifact remotes; no build or integration commands are run.
  Symlinks display their targets and are not followed for previews.
  Press `p` or **Pull artifact from remotes** to download the selected element
  with `bst artifact pull --deps none`, using the same project and options.
  This action also works when the initial listing reports a missing artifact.
  On success the file tree is reloaded and any old preview archive is discarded.
  Errors are shown in the viewer and can be retried; Escape cancels the pull.
  Only the selected element is pulled, without its dependencies; downloaded data
  remains in BuildStream's cache after closing the viewer.
- `b`: show the resolved element configuration, including build commands where
  supported by its kind, plus variables and environment (`bst show`). These are
  the effective settings, rather than the original `.bst` YAML or a build log.
- `s`: show source provenance and browse files directly in an existing workspace.
  Without a workspace, press `f` or choose **Load source files** to create a
  temporary `bst source checkout --deps none --include-build-scripts` and browse it.
  The checkout includes generated build scripts; these are not executed. The source view
  explains the operation and shows its command with the project's options.
  BuildStream uses its source cache and fetches missing sources from configured
  remotes or upstream. The temporary checkout is removed on close, cancellation,
  or error; fetched sources remain in BuildStream's cache.

The viewers load on demand without blocking navigation back to the tree. Escape
or `q` closes a viewer and cancels its pending command, preserving tree expansion
and selection. Use Tab/Shift+Tab to switch between files and the text pane;
↑/↓ or `j`/`k` select files, ←/→ or `h`/`l` close/open directories, and Enter
previews a source or artifact file.
Page Up/Down scroll the focused widget. Press `i` to restore the source provenance
or full artifact listing after inspecting a file. Text is read-only, previews
are limited to 256 KiB, binary files are identified, and symlinks are not browsed.
Dotfiles and hidden directories are included in the source browser, for both
workspaces and temporary checkouts. Symlinks remain excluded from that browser.
Workspace contents reflect current local edits, not necessarily the built artifact.
Each reopened viewer queries the live project again using the same directory,
options, and strict mode as graph loading. Snapshot browsing keeps these actions
unavailable. The live viewers need the project and its local files.

## Comparison

`bst-graph-diff` defaults to `--format flat`. Each changed element gets one line, sorted by
its full name. `+`, `-`, and `~` mark additions, removals, and modifications.
Each dependency change appears on the line for the element that declares it,
with its build/run types. If several elements have the same old and new values
for the same parameter path, their lines reference one shared entry such as `@1`.
Resolved `config`, `vars`, `env`, and `public` changes are shown by parameter path
when both snapshots contain details. Comparisons preserve scalar types inside
mappings and lists, so changing `false` to `0` or `1` to `1.0` counts as a change.
`--all` includes unchanged elements.

```text
Packages: +1 -1 ~2 | edges: +1 -1 ~0
~ app.bst | deps: + new-lib.bst [run], - old-lib.bst [run] | @1
~ compiler.bst | @1
+ new-lib.bst
- old-lib.bst

Shared parameter changes:
  @1 env/CFLAGS: "-O2" -> "-O3"
```

Renames appear as removal plus addition. Target and snapshot metadata changes
appear above the package list. Run `bst-key-explain` for input and cache-key analysis.
`--color auto` (the default) enables terminal colors unless `NO_COLOR` is set.
Use `--color always` to preserve colors through a pipe or `--color never` to
disable them. `--tui` opens the interactive change inspector described below.

`--format tree` shows paths from targets to dependencies, including the ancestors
of changed elements and edges. Add `--all` to include unchanged branches.
`--reverse` selects tree output by default and shows dependencies followed by
their consumers:

```sh
bst-graph-diff before.json after.json --structure-only --reverse
```

For example, removing `compiler.bst -> lib.bst` while keeping `app.bst -> lib.bst`
produces this reverse tree (the unchanged direct use by `app.bst` is omitted):

```text
Nodes: +0 -0 ~0; edges: +0 -1 ~0
Reverse dependencies (dependency -> consumers):
  lib.bst
`--   compiler.bst [- run -> none]
    `--   app.bst [build]
```

Here the edge annotation on `compiler.bst` describes its dependency on `lib.bst`.
This shows changed declared relationships and context, not a calculation of
whether a target lost all transitive paths to a dependency. Use `bst-closure-diff`
for that comparison. `--reverse` only changes
tree presentation; JSON edge directions, counts, and `--check` are unchanged.

By default all fields are compared, including cache keys. To focus on a dependency
reorganization or specific attributes:

```sh
bst-graph-diff before.json after.json --structure-only
bst-graph-diff before.json after.json --ignore-fields key
bst-graph-diff before.json after.json --fields kind source_info workspace
```

`--fields` selects attributes and `--ignore-fields` excludes attributes. Available
fields are `kind`, `key` (cache key), `source_info`, `workspace`, `details`
(resolved inputs), and `metadata` (snapshot metadata). These options and `--structure-only` are mutually exclusive.
Node additions/removals, dependency edges and their build/run types, and targets
are always compared. `--structure-only` skips all attributes and snapshot metadata.
Filtering applies to flat, tree, and JSON output, counts, and `--check`. Nodes changed
only in ignored fields disappear from the diff. JSON node `old`/`new` objects
contain only selected attributes (empty objects in structure-only mode).
`--all` can be combined with any filter to show unchanged elements as context.

Normal success exits 0. With `--check`, differences in the selected comparison exit 1.
Errors exit 2. JSON output has its own `format_version: 1`, a summary, node and edge
changes with `old`/`new`, and metadata changes.

## Why a dependency is present

```sh
bst-why image.bst binutils.bst -C /project -o arch aarch64
bst-why binutils.bst --target image.bst --target sdk.bst --scope build
bst-why binutils.bst --snapshot graph.json --format json
bst-why image.bst binutils.bst --snapshot - --scope run < graph.json
```

Ask about an exact element name in a live graph or a saved snapshot. With a
snapshot, omit the target to inspect all saved roots. You can also use any
loaded element as a root. Each target has its own answer.

The default `--scope all` shows a shortest path in the full graph and one
for each applicable role. A build path starts with a build edge and follows
runtime edges. A run path uses only runtime edges. A build tool's own build
dependency can appear only in the full graph. Each hop shows all its declared
types. The report also lists the other direct edges introducing the element
in each scope, excluding cycles that first pass through the element itself.
Identical views share a path in text. JSON keeps them separate under
`targets[].scopes` with `path`, `edges` and `introducers`.

For declaration locations, update the private backend with
`./contrib/install-bst-tools.sh --force --provenance` and use
`bst-why image.bst binutils.bst --provenance` or capture a new
`bst-snapshot image.bst --provenance -o graph.json`. When the loader merges
repeated declarations, the location refers to the first retained declaration.
Stock and older snapshots still work. Missing origins are null in JSON.
Offline queries read only the snapshot.

Exit status is 0 if at least one root reaches the element or is the element
itself, 1 if none reaches it in scope, and 2 for invalid input, including a
name absent from the graph.

## Impact analysis and removal simulation

Use `bst-impact` to find consumers of an element, try a graph edit in memory,
or measure what actually changed between two saved graphs. It runs without
Textual. Offline queries never invoke `bst`. Live queries capture the selected
targets through `bst show`. No mode writes project YAML or snapshots, starts
a build or checks the artifact cache.

### Find consumers

```sh
bst-impact llvm.bst image.bst sdk.bst -C /project -o arch aarch64
bst-impact llvm.bst --snapshot graph.json
bst-impact lib.bst --snapshot graph.json --target delivery.bst --scope run --format json
```

The first element is the dependency of interest. Live queries need at least one
root. Snapshot queries default to all saved roots. Use positional roots or
repeat `--target` to select a subset or an element nested under a saved root.
Use exact element names, including junction prefixes. Analysis covers only
the loaded graph.

Each root gets a shortest path and two disjoint consumer lists. A consumer
with a direct edge to the element is counted once as direct even if an
indirect route also exists. The JSON `transitive` list contains the remaining
indirect consumers. The queried element is excluded from both lists.

By default, `--scope all` shows three overlapping views. **Full graph** follows
every edge, including the build tools of build tools. **@build** follows one
build edge and then runtime edges. **@run** follows runtime edges only. For
example, if image builds against SDK and SDK builds against clang, clang is
in the image's full graph and in the SDK's build environment. The image's
build environment does not inherit clang through those two build edges.
Use `--scope build` or `--scope run` to show just that view.

### Try removals

```sh
bst-impact image.bst --remove gdb.bst
bst-impact image.bst --remove-edge gdb.bst binutils.bst
bst-impact --snapshot graph.json --target image.bst --remove-role image.bst debug.bst run
bst-impact --snapshot graph.json --remove gdb.bst --remove-edge app.bst lib.bst --format json
```

- `--remove ELEMENT` removes the element and all incident edges. Its dependencies
  can still serve other consumers. Select surviving roots with `--target` if
  the element is itself a saved root.
- `--remove-edge FROM TO` removes the complete declaration from consumer to
  dependency, leaving other consumers untouched.
- `--remove-role FROM TO build|run` removes just one role. Dropping `run` from
  a `build/run` dependency preserves its build role.

Repeat or combine these options to simulate one batch. All edits are validated
against the original graph. An unknown node, edge or role is an error. Each
view reports counts excluding the target and lists packages that lost their
last path. **Still reachable** shows a surviving path for every package
affected by a cut that remains reachable, even when its shortest path stayed
the same. An edge cut outside the selected view has no effect on its counts.

To simulate candidates identified by `bst-usage`, use a strict snapshot
with [trace review](#simulating-unobserved-build-roles). This selects only
the build side of a declaration and leaves the runtime side in place.

### Compare with an actual change

```sh
bst-impact before.json after.json --target image.bst
bst-impact --compare before.json - --scope run --check --format json < after.json
```

Use `--compare` for arbitrary filenames. Two positional `.json` files are a
shorthand. A single `-` reads stdin, including with `--snapshot -`. Comparisons
use common roots and list changes in root coverage separately. Explicit targets
must exist in both snapshots.

In JSON, `targets[].scopes` contains the selected views. For a comparison or
simulation each view has `before`, `after`, `added`, `removed` and `retained`
with witness paths. Only real comparisons report observed cache key changes
for the root and elements present in both versions of the selected view.
Missing keys are listed as unknown. Simulation cannot recalculate plugin
inputs, validate that an edited project will build, or predict artifact
contents and rebuilds.

Normal success exits 0. With `--check`, exit 1 means a queried element is
reachable, a simulation changed membership in a reported view, or a real
comparison changed membership, target coverage or a known key. A lost
route alone does not trigger the check. Input errors exit 2.

## Semantic dependency comparison

```sh
bst-closure-diff before.json after.json
bst-closure-diff before.json after.json --scope run --check
bst-closure-diff before.json after.json --target app.bst --format json
bst-closure-diff before.json after.json --tui
```

`--scope run` reports only changes to the runtime closure. `--scope build`
reports only changes to the build closure. `--scope all` shows both roles.
With an explicit `--target`, text output starts with **Selected-root closure
changes**. Otherwise it starts with **Snapshot-wide dependency changes**.
The snapshot-wide section compares the union of each role's closures across
all elements in each snapshot, even when `--target` is set.
A package is counted once per role. Removal means it is no longer used in that
role by any element in the snapshot. For build, this includes packages reached
through runtime edges below build dependencies.

The selected-root section includes **Still reachable** and drives `--check`.
For example, a library can disappear from one target while remaining in
another. The selected target then reports one removal and the snapshot
total reports none. JSON exposes the snapshot-wide
section as `snapshot_totals`. Use `--all` or JSON for the complete list.
For a package that moves from runtime to build-only use, the report can show
the following totals and package rows.

```text
@build  +1 -0 packages
@run  +0 -1 packages
...
+ lib.bst@build
- lib.bst@run
```

This compares **reachable elements relative to each common requested target**,
using either basic or detailed snapshots. No new snapshot fields or BuildStream
installation are required. Use `--target` to compare from any element present in
both snapshots, including a dependency of a snapshot root. For example, use
`--scope run --target delivery.bst` to compare delivery's runtime dependencies
when the snapshots were taken from an SDK root.

`--scope all` (the default) compares both roles:

- **run**: the target's transitive runtime dependencies;
- **build**: its direct build dependencies plus their transitive runtime dependencies.

A dependency can have both roles. Build dependencies of build dependencies, and
build dependencies of runtime dependencies, are not automatically part of these
closures. The target itself is always excluded, including in cyclic snapshots.

Each role reports **added**, **removed** and **still reachable** separately.
Removing `app -> lib` while retaining `app -> mid -> lib` keeps `lib` in the
runtime closure, so it contributes to the route changes count. Route changes
include longer routes even when the shortest witness stays the same.
`--all` includes unchanged members. Totals count target/dependency pairs within
each role, so a shared dependency can contribute to several targets.

`--check` exits 1 for membership changes in the selected role or changes to the
requested target set. Route-only changes exit 0. Use `bst-graph-diff` to review
raw edge declarations and `bst-key-explain` to inspect cache-key changes.

Targets requested on only one side are listed separately and their closures are
not compared: omitting a target from a capture is not evidence that its libraries
were removed. Repeated `--target TARGET` limits comparison to elements present
in both snapshots and ignores other target-selection differences. With no common
targets, the report explicitly states that there is no comparable closure.

Text output shows at most ten entries per category, target and role, with
exact totals. The `all` report also lists raw declared edge changes in a separate
section. **Nested consumer closure changes** then compares build and runtime
membership from consumers whose outgoing declarations changed below the
selected roots. A package can disappear from such a consumer's closure while
another path still makes it reachable from a selected root. This section keeps
the consumer totals separate from the root totals and `--check`. Use `--all`
or JSON for the complete nested list. JSON exposes it as `nested_closures` and
retains the combined `summary` and `targets[].changes` for
`--scope all`. It also provides `summary_by_role` and `targets[].by_role`.
`declared_edges` contains raw declared types in `all`. For `run` or `build`,
it contains only changed edges participating in that closure, with `old` and
`new` projected onto the selected role. For example, removing a runtime edge
under a build dependency can appear as `build -> none` in the build closure.
Colors follow the usual `--color` and `NO_COLOR` rules.

### Standalone closure TUI

`bst-closure-diff --tui` opens a dedicated comparison. Select a common target
and use **e** to switch between two views:

- **Closure effects** lists additions, removals and dependencies that remain
  reachable by a changed route. With `all`, rows carry `@build` or `@run`.
  The detail pane shows witness paths and changed edges for the row's role.
- **Declared edges** shows changed edges in the selected closure. Select
  `all` to inspect raw declarations such as `build/run → build`. Replacing
  `bootstrap.bst` with `linux-base.bst` appears as a removed and an added edge.
  Selecting a nested consumer's edge also shows changes to that consumer's
  build and runtime closures.

Use **t** for target, **s** for scope, **f** for closure category, **/** to search,
**Enter** to focus the detail pane, **Esc** to return to the list and **q** to exit.
`--all` includes unchanged closure members. `--check` still uses the comparison
scope supplied on the command line when the app exits.

In the combined inspector, press **m** for reachability or start with
`bst-closure-diff OLD NEW --explain --tui`. Press **Esc** to return to input changes.

Both closure screens display up to 200 rows per page. Press **[** or **]**
with the table focused to switch pages. Arrow keys and **j** / **k** cross
page boundaries. Search covers the full result, including the hidden middle
of long names. The detail pane keeps the full name. Filtering preserves the
selected row when it still matches. Counts and JSON cover all pages.

Reachability describes declared elements, not the final staged file set or a
prediction that a build will run. The comparison is exact for the loaded snapshot
graphs and does not search for consumers outside them.

## Unified review

```sh
bst-review before.json after.json
bst-review before.json after.json --target image.bst --scope run --group-by cause
bst-review before.json after.json --archives lib.bst old.tar new.tar
bst-review before.json after.json --cas-trees lib.bst "$OLD_TREE" "$NEW_TREE"
bst-diff old.tar new.tar --archives --format json > lib-diff.json
bst-review before.json after.json --artifact-report lib.bst lib-diff.json
```

For [offline release review](docs/release-review.md), use
`bst-review --compare-releases BEFORE AFTER` with the same bundle bindings
and selector as `bst-sbom`.

Use two snapshot **files** in a terminal for snapshot review. The UI never invokes a build, fetches
an artifact or edits a project. The initial root is the first explicit
`--target` or the first name in the sorted union of the captured roots. Repeat
`--target` to offer several exact names, including nested elements. An element
present on just one side is valid. The scope filter uses the union of the
before and after walks so removed dependencies remain visible. The list
includes the target, observed changes, closure effects and attached artifacts.
Use `--all` to include unchanged dependencies.

| Key | Action |
| --- | --- |
| `t`, `s` | Choose the target or scope. The selected scope filters membership. Section diffs still show the complete declaration or input. |
| `/`, `j`, `k`, `[`, `]` | Search all pages, move by row or switch page. |
| `0`, `1`, `2`, `3` | Show all listed elements, local inputs, dependency candidates or unexplained key changes. |
| `d` | Inspect both witness paths, edge types, captured YAML locations and direct dependency changes. |
| `m` | Open the closure comparison for the active root. Enter on a row follows that element back into review and clears list filters. Esc returns without changing the selection. A one-sided target uses the paths section. |
| `i`, `h` | Inspect resolved input diffs and toggle saved YAML history. |
| `Shift+K` | Inspect old and new cache keys, observed evidence and possible downstream consumers. |
| `f`, `c` | Open an individual section, including snapshot context, or toggle full diff context. |
| `p` | Compare build plans and optional observed jobs. Use `x` to toggle differences, `/` to search, Enter or Shift+K for keys and `i` for inputs. |
| `b` | Return to cache history in `--run` mode, keeping the filter and cursor. |
| `a` | Open the selected element's attached artifact comparison. |
| Enter, Esc, `q` | Focus details, return to the list or quit. |

Both snapshots need `--details` for resolved input diffs. Capture with
`--provenance --history` for locations and override chains. Start review
with `--history` to expand captured history. The cause selector is optional
and uses the same evidence as [bst-key-explain](#group-changes-by-candidate-cause).
Selected target and scope limit the list. Key candidates and groups use
the complete snapshots, including build tools outside a runtime closure.

The plans screen computes both predictions on first use. Capture each
revision with `bst-snapshot --cache-state --details` before building it, or
use `--cold` to compare empty-cache simulations. Supply `--build-history FILE`
and optionally `--jobs N` to compare timing estimates. `--actual LOG` binds
[one build log](#checking-a-prediction-against-a-build-log) to the **second**
snapshot. Plan totals cover each snapshot's own roots or all explicit
`--target` names present on that side. `--deps` controls planning independently
of the current navigation target and `--scope`. Following a job switches to
a covering target and expands the scope when needed. A log-only job with
no path in either snapshot has no input or key view.

Snapshots contain no artifact bytes. Attach one pair per exact in-scope
element. Saved provider names and keys are checked separately against
the before and after snapshots. Contradictions stop review. When either
identity is unavailable, the association is labeled manual. A snapshot
key cannot authenticate an archive or identify its files-tree digest.

- `--archives ELEMENT OLD.tar NEW.tar` compares saved tar files on demand.
- `--cas-trees ELEMENT OLD_TREE NEW_TREE` reads two local files-tree digests
  in `HASH/SIZE` form. Install the CAS extra and optionally set
  `--cas-directory` and `--cas-index`. No project query or pull is performed.
- `--artifact-report ELEMENT REPORT.json` replays a saved bst-diff v1 report.
  It only shows captured changes, analyses and text diffs. Opening a report
  never executes a command from it.

Press `a` on an element to open its file list. Local pairs use the
[bst-diff comparison engine](docs/diff.md). Use `/` to filter, Enter to
preview text and `v` to scroll details. Esc returns to the list and then to
the selected element. In the file list, `a` runs abidiff and `b` runs Bloaty
on a pair of ELF files. Press `d` for diffoscope on a regular file pair,
or Shift+D for whole tar archives. External analyzers are optional and
run only on request. During analysis Esc cancels the process and returns
to the snapshot review. Closing the screen releases private copies.

### Reviewing cache history

Open the same ordered snapshot and log pairs as [bst-cache-audit](#auditing-cache-efficiency)
directly in the terminal. Use a strict **pre-build** snapshot for every log.
The optional `--days` window uses dates at the start of snapshot filenames.

```sh
bst-review --run runs/2026-12-01.json runs/2026-12-01.log \
           --run runs/2026-12-02.json runs/2026-12-02.log \
           --run runs/2026-12-03.json runs/2026-12-03.log --days 7
```

Use [`bst-review --pressure runs/pressure.json`](docs/cas.md#relate-growth-to-later-build-time)
to see the packages with the most new file content alongside key losses
and later build times. Use `--top 5 --pattern '*llvm*'` to narrow the
ranking while keeping the complete worker totals.

With `--run`, the cache screen lists successful jobs with repeats first, longest first
within each group. The top summary covers the whole audit regardless of
search, selected target or scope. The evidence column distinguishes matching
full keys from snapshot-supported prefixes. For a repeated build it describes
the match between jobs. The details show the selected job's own log key,
total repeated time for that element and key, and cache state changes since
the immediately preceding run.

| Key on the cache screen | Action |
| --- | --- |
| `r`, `p`, `u`, `0` | Show repeats, pulls, unverified jobs or all successful jobs. |
| `s` | Show runs in chronological order, including failed, incomplete and fully cached runs. |
| `/`, Esc | Search all pages for an element, key or snapshot. Esc returns focus to the list. |
| `j`, `k`, `[`, `]` | Move by row or by page. |
| Enter, `Shift+K`, `i`, `d` | Compare the indicated snapshots and open keys, inputs or dependency paths. Enter on a run opens its comparison at a target. |
| `v` | Switch between the earlier matching build and the immediately preceding run. |
| Esc from the list | Return to the current comparison without changing it. |

For a repeated build, Enter compares against the audit's `prior_build_run`.
For example, after a key changes from A to B and back to A, the third build
can be compared to the first, or to the second with `v`. Other jobs and
run rows use the immediately preceding snapshot. A first run or a repeat
within one run can compare a snapshot to itself. The header shows the pair.
Press `p` in the comparison to inspect the plans and the ending run's log.
Press `b` to return to the same cache row and search.

Review starts with the latest pair behind the cache screen. Job navigation
selects a covering root and widens scope when needed. A log-only job with
no path from the review roots remains visible in the audit. Keep snapshots
and logs unchanged while browsing. If a selected file changes, restart the
review. Use the fixed two-snapshot mode for `--actual`, `--archives` and
`--artifact-report`, which bind evidence to a specific pair.

## Dependency policies for CI

```sh
bst-lint image.bst -C /project -o arch aarch64
bst-lint --snapshot graph.json --config contrib/bst-tools/examples/lint.yml --format json
bst-lint --snapshot graph.json --target image.bst --fail-on warning
bst-snapshot image.bst | bst-lint --snapshot - --format json
```

Without a configuration, cycles are errors and potentially redundant
declarations are warnings. A YAML or JSON policy **replaces** the defaults.
See the [complete example](examples/lint.yml). The top level requires
`version: 1` and a nonempty `rules` list. Each entry needs a unique string
`id` and a `type`. Optional `severity` is `error` or `warning`. Optional
`targets` restricts a rule to matching roots. Patterns in `targets`, `match`
and `exclude` are nonempty lists of case-sensitive shell globs over the
entire junction-qualified name. A star matches slashes. Exclusions take
precedence and only suppress findings for the matching dependency.

| Type | Behavior |
| --- | --- |
| `forbidden-dependency` | Requires `match`. Supports `exclude`, `direct: true` and `scope: all\|build\|run`. Defaults to transitive, full graph. |
| `runtime-tool` | Requires `match`, optionally `exclude`. Follows runtime edges only. The policy names the tools explicitly. |
| `cycle` | Reports a real loop per reachable strongly connected component in the full graph, including self loops. |
| `unused-build-dependency` | Advisory review of direct build roles using [trace evidence](#checking-build-usage-in-ci). Optional `match` and `exclude` filter providers. |
| `redundant-dependency` | Reviews each reachable consumer's direct declarations, separately for build and run. Optional `match` and `exclude` filter the dependency. A warning includes an alternative path with the same role. |

For an offline query the default roots come from the snapshot. Explicit roots
must exist. A live query needs at least one root and uses BuildStream's resolved
names. The selected root itself is excluded from forbidden/tool matches.
Build scope follows one build edge and then runtime edges. Redundancy checks
exclude the tested edge and paths through the declaring consumer. A direct edge
may carry configuration, so inspect it before changing YAML. Live BuildStream
may reject cycles during loading. Use a previously captured graph to inspect
cycles when no live graph is available.

Exit codes are **0** below the threshold, **1** for findings at or above the
threshold, **2** for invalid configuration, graph or capture errors, and
**130** on interruption. The default `--fail-on error` lets warnings pass.
Use `warning` to fail on either severity or `never` to collect findings only.
Trace advisories are reported at both thresholds and never fail a build.
JSON includes `failed`, `summary`, the roots each rule covered in `applied`,
and ordered `findings`. Each finding has a path, declared edge types and an
optional YAML origin. For cycles and review candidates, `access_path` connects
the target to the loop or declaring consumer. An unmatched rule has an empty
root list. No project files or snapshots are rewritten.

### Checking build usage in CI

Capture a strict snapshot and a JSON Lines journal on each revision, using
the same targets and explicit options. Use an isolated cache for each run
so the consumer actually builds. See [tracing local builds](#tracing-local-builds)
for the sandbox and installation requirements.

```sh
# On the base revision. Repeat with "after" on the proposed revision.
bst-snapshot app.bst --option arch x86_64 -o before.json
bst-trace --file-access --option arch x86_64 -o before.jsonl app.bst

bst-lint --config contrib/bst-tools/examples/lint-usage.yml \
    --baseline before.json --baseline-trace before.jsonl \
    --snapshot after.json --trace after.jsonl --format json
```

Use the [example policy](examples/lint-usage.yml) to run just this check.
With no policy, `--trace` adds `unused-build-dependency` to the usual
graph checks. To review a single revision, omit both baseline options.
Pass original journals from `bst-trace`. The linter uses the same replay
and ownership checks as `bst-usage`. Repeat each trace option for multiple
runs. One journal or snapshot may come from stdin (`-`).

The check covers reachable consumers, including nested elements. A warning
requires an unobserved direct build role in every attempt on the current
side. New declarations and previously observed dependencies can both
appear in `findings`. Identity includes rule, root, consumer, provider
and build role. Existing and resolved warnings go to `baseline.existing`
and `baseline.resolved`. A change in file use alone has `changed_edge: null`.
A dual declaration retains its runtime role.

Trace comparisons always require matching project name, BuildStream version,
explicit options and strict mode. Each trace must match **its own** snapshot's
keys and [recorded context](#when-trace-evidence-is-comparable). Across
revisions keys may change. Known conflicts, including different plugin
fingerprints, invalid inputs and mismatched keys exit 2. Compare architectures
in separate jobs. Missing journal context skips the comparison for that
consumer, including apparent fixes. The existing baseline check still
requires both snapshots to identify their project, version, options and
strict mode.

`usage` lists evidence and skipped comparisons per consumer. Missing attempts,
failed builds, lost events and cached or unsupported actions suppress findings
and apparent fixes. Both sides must have matching targets, observer, attempt
and action counts, and [syscall coverage version](BUILD_TRACE.md#syscall-coverage).
An unresolved access on either side skips the comparison, even with equal
counts. Zero-byte reads and other informational counts may differ.
Ambiguous owners, integration commands and metadata-only probes protect
the affected providers. Equal
coverage can still be partial. Investigate with `bst-usage` and verify changes
in a disposable build.

These warnings carry `advisory: true`. They count in the summary but never
trigger exit 1, even under `--fail-on warning`. The rule only accepts
`severity: warning`. Other policy rules retain their configured thresholds.

### Checking regressions against a baseline

Pass a graph snapshot to `--baseline`. Use the same policy for both sides.

For like-for-like CI checks use the following command.

```sh
bst-lint --snapshot after.json --baseline before.json --strict-context --format json
```

The optional guard requires strict keys and matching project name,
BuildStream version and explicit project options, including the architecture
when passed with `--option`. Missing or conflicting evidence for these
fields exits 2 even with `--fail-on never`. If either side records a plugin
inventory, the guard requires it on both sides and checks equality. Two
legacy snapshots without inventories remain usable with unknown plugin
compatibility. With this guard, size budgets
require full matching keys for measured artifacts and timing budgets require
[context-bound history](#estimating-rebuild-time). Without the guard,
cross-configuration review is allowed. JSON `baseline.context` gives
`matching`, `conflicting` or `unknown` per field. Text warns on conflicts.

New captures record the literal name in the nearest readable `project.conf`
when available. Older snapshots can lack this field. Context equality
does not account for implicit host defaults, user configuration or worker
performance. Pass architecture and other relevant options explicitly.
For example, save `before.json` on the base revision, then run the comparison
on the proposed revision with the same project options.

```sh
bst-snapshot image.bst -o before.json

# After switching revisions
bst-snapshot image.bst -o after.json
bst-lint --baseline before.json --snapshot after.json \
    --config contrib/bst-tools/examples/lint-baseline.yml --format json

# Alternatively, check a live project against the saved baseline
bst-lint image.bst -C /project --baseline before.json --config rules.yml
```

Either snapshot can come from stdin using `-`. The current snapshot's roots
or the live project's resolved targets select the comparison. Use `--target`
to narrow it. Every selected target must exist in both graphs. Additional
baseline roots are ignored. Use comparable configurations, including the
same architecture, unless you intend to check an option change.

Only new non-advisory findings and exceeded budgets count toward `--fail-on`.
The baseline text report shows up to 20 rows per rule and target, with
exceeded budgets first. Use `--limit N` to change this. Counts, exit status
and JSON include all rows. Without `--baseline` the existing single-graph
checks are unchanged.

- For forbidden dependencies and runtime tools, identity consists of the
  rule, selected target, scope and dependency. Moving a declaration or
  finding a shorter path leaves the original finding in place.
- Redundancy also tracks the declaring consumer and the specific role.
  Changing the alternative route alone does not count as a regression.
- Cycles are checked per target. A newly cyclic directed edge triggers one
  finding for its component even if another loop was already present.
  A component is resolved when none of its old edges remain cyclic.
- JSON `findings` and `summary` cover new issues only. `baseline.new` is their
  count. `baseline.existing` and `baseline.resolved` list retained and fixed
  graph findings. `changed_edge` highlights a newly traversable edge on the
  witness, with previous and current roles and optional YAML origin. Use
  `bst-snapshot --provenance` to capture locations. Other changed edges
  can also contribute.

The [baseline policy](examples/lint-baseline.yml) runs with two snapshots.
It uses `forbidden-dependency` with `scope: run` and `match: ["*"]` to report
each added runtime dependency as a warning, even for one-for-one replacements.
It separately treats a net increase in the runtime package count as an error.
Adjust the example limits to your project.

#### Growth budgets

Each growth rule needs `--baseline` and exactly one nonnegative limit.
`max-increase` uses the rule's units (whole numbers except for seconds).
`max-percent` allows a relative increase over the old value. Equality passes.
Any increase from zero exceeds a percentage limit. All comparisons appear
in JSON `metrics` with `before`, `after`, `delta`, `unit`, `limit`, `relative`
and `exceeded`. Budget findings contain those measurements instead of a
graph path.

| Type | Per-target measurement | Additional inputs |
| --- | --- | --- |
| `runtime-growth` | Count distinct runtime dependencies excluding the root. Includes added and removed names. | None |
| `rebuild-growth` | For each dependency selected by required `match` and optional `exclude`, count strict rebuild candidates if its key changes, including itself. Uses the `bst-optimize` model. An absent dependency counts as zero. | Acyclic graphs |
| `size-growth` | Sum logical artifact file bytes for the root and its runtime closure, counting each element once. The result excludes integration effects and compression. | `--baseline-size` and `--size` |
| `critical-path-growth` | Estimate cold build critical path in seconds with the `bst-plan` scheduler and the same median job times on both sides. | `--build-history` covering both cold plans |

The rebuild and timing budgets model graph changes. Actual builds also
depend on the cache and scheduler. Use `bst-plan --actual` to check job logs.
For size and timing budgets, enable the commented rules in a copy of the
example policy and collect the following inputs.

```sh
# Run bst-du alongside bst-snapshot on each corresponding revision
bst-du image.bst --scope run --format json > before.du.json
bst-du image.bst --scope run --format json > after.du.json
bst-build-history before.log after.log -o timings.json

bst-lint --baseline before.json --snapshot after.json --config rules.yml \
    --baseline-size before.du.json --size after.du.json \
    --build-history timings.json
```

Generate both reports with a `bst-du` version that includes `kind` and
`key` in each element row. Lint verifies both fields against the snapshot
and recomputes the selected closure from the graph. For offline archives
the caller supplies the artifact-to-element association. Missing targets,
incomplete reports, mismatched keys, blocked cold plans and missing timings
exit **2**, even with `--fail-on never`.

For a CI gate, add `require-bound: true` to the `size-growth` rule.

```yaml
version: 1
rules:
  - id: image-bytes
    type: size-growth
    max-increase: 0
    require-bound: true
```

This requires a matching full key for each measured runtime element
on both sides. Use live checkout, `bst-du --cas` or a
[verified offline export](#offline-size-evidence). Lint prints counts by
source for each side and includes them in `metrics[].size_evidence`.
A stack or junction contributes zero own bytes. Its runtime dependencies
still need evidence.

`--strict-context` checks snapshot compatibility and requires full
artifact keys for size comparisons. A plain `--archive` input inherits
the snapshot key, so a stale tar can still pass that check. With the
default `require-bound: false`, lint accepts these measurements
(`unbound_archive`) and complete older v1 reports (`legacy`). With the
rule enabled, either source exits **2** even with `--fail-on never`.
For a zero-byte allowance and default error handling, 5 to 20 bytes
exits **1** and 5 to 5 exits **0**.

## Interactive change analysis

Capture resolved inputs **before and after** the change:

```sh
bst-snapshot -C /path/to/project app.bst --details -o before.json
# Change source refs, element configuration, or project settings.
bst-snapshot -C /path/to/project app.bst --details -o after.json
bst-graph-diff before.json after.json --tui
# For scripts / CI:
bst-key-explain before.json after.json --format json --check
```

`--details` adds effective `config`, `vars`, `env`, and `public` mappings to the
same framed `bst show --deps all` query that captures the graph. No build, track,
source checkout or artifact export is run. As with ordinary graph capture,
project loading can require junction sources and project plugins. The two
snapshots should use the same targets, options and BuildStream version.
Detailed snapshots may be substantially larger and can contain environment values,
URLs or credentials present in project configuration. Treat them as project data.

The inspector opens on **All**, with the requested targets from either snapshot
listed first, including unchanged targets. Press **1** to focus on observed local changes. The header always reports the total changed elements and category
counts. The left pane lists each element once. The overview on the right shows
a short summary and a color-coded diff for each changed section except the cache key.
Within replacement lines, changed words and punctuation have a contrasting background
in both the overview and the full section diff. Long diffs are abbreviated only in the overview. Related-element lists show up
to 100 entries with exact total counts; JSON explanation exports the full lists.
Observed local origins are listed before intermediary keys.
Use the section picker to view the complete selected section. Cache-key hashes
are available in their own section, rather than filling the overview.

- `0` / `1` / `2` / `3`: all changes / observed inputs / dependency candidates /
  unexplained changes. Added and removed elements appear under All.
- `/`: filter names, including junction-qualified names; Escape returns to the list.
- Arrows or `j`/`k`: select an element. Tab switches focus between controls.
- `f`: select a changed section, dependency candidates, changed consumers, or context.
- `c`: toggle three lines versus full diff context in a selected section.
- `m`: inspect per-target semantic dependency effects; Escape returns to input changes.
- `q`: exit. `--check` retains the same exit semantics after closing the inspector.

`--all` also lists unchanged elements. Existing `--fields`, `--ignore-fields` and
`--structure-only` filters apply to the comparison and analysis. Snapshot context
remains available for interpreting results. `--reverse` is a tree-output option
and is rejected with the TUI. The inspector adapts to narrow terminals by stacking
the element list above the detail pane. For identical snapshots or context-only
changes, the targets remain selectable and the header reports zero changed elements.

The categories describe **evidence, not proven causes**:

- **Observed inputs:** captured source information, kind, workspace presence,
  resolved settings, or outgoing dependency declarations changed. Settings can
  change without changing the cache key, for example a nocache environment value.
- **Dependency candidates:** the selected element's resolved key changed, and a
  build input's resolved key or build-closure membership changed. Both snapshots
  must confirm strict mode. Build inputs mean direct build dependencies plus
  their runtime closure; a runtime-only dependency of the element is not sufficient.
- **Unexplained:** no supported candidate or observed local change was found.
  Unresolved keys and unconfirmed strict mode never receive dependency attribution.
- **Added / removed:** an element exists on only one side.

Changed consumers are the changed elements that list an element as a dependency
candidate; they are not a prediction that a build will run. An origin with a changed key but no captured local evidence remains in the
unexplained category, even when it is a dependency candidate for another element. No private
BuildStream key reconstruction is attempted: plugin unique keys, sandbox settings,
project fatal-warning configuration, and environment nocache rules are not fully
captured. Workspace file contents are not captured. Version and option differences
are called out in snapshot context.

Old snapshots remain useful for graph/key/source comparisons. If either snapshot
lacks details, resolved-input comparison is skipped and the inspector reports the
coverage gap. Missing details are not treated as an input removal, and the gap
alone does not trigger `--check`. Use `bst-key-explain` for a bounded text analysis
or `bst-key-explain --format json` for the complete evidence report.
Snapshot and noninteractive diff commands still do not import Textual.

### Group changes by candidate cause

```sh
bst-key-explain before.json after.json --group-by cause
bst-key-explain before.json after.json --group-by cause --format json --check
bst-key-explain before.json after.json --group-by cause --tui
```

The default view stays grouped by element. The cause view groups identical
input paths with the same typed before/after values and captured locations.
Without provenance, matching values alone cannot establish a shared YAML source.
An unchanged direct substitution such as `CFLAGS: "%{flags}"` is grouped
under the changed variable when both captures confirm the reference. The
original diff remains in `input_changes` with links in `derived_inputs`.
The report also identifies changes to sources, workspaces, kinds, elements,
declared edges and build input membership.

Each group separates direct observations (`elements`) from possible downstream
effects (`consumers`) and lists affected roots (`targets`). Propagation through
shared build inputs requires strict mode on both sides and resolved, changed
keys. A runtime-only dependency of the target does not establish such a link.
These are candidate explanations. They do not predict cache hits or builds.

In the TUI, select a cause or **Unexplained** to filter the existing inspector,
then inspect the input or edge diff. JSON connects `groups[].id` to
`records[].group_ids` and reports `multiple`, `unexplained` and
`context_changes`. Counts can overlap. Text samples up to ten members per
list. JSON retains every member. Field filters and `--check` keep their usual
comparison semantics.

### Input sources on both sides of a diff

Capture source locations with each snapshot to connect changed resolved settings
to their winning YAML definitions and transitive variable references:

```sh
bst-snapshot app.bst --provenance --history -o before.json
# Change project inputs, or use different --option values for the second snapshot.
bst-snapshot app.bst --provenance --history -o after.json
bst-key-explain before.json after.json
bst-key-explain before.json after.json --history
bst-key-explain before.json after.json --format json
bst-graph-diff before.json after.json --tui
```

`snapshot --provenance` implies `--details` and uses the private backend for
every query in the snapshot. Each query can capture up to 256 MiB per output stream
with provenance or 32 MiB otherwise. For larger graphs, pass e.g.
`--output-limit 536870912` (512 MiB) to `bst-snapshot`. Add `--history` to capture the full YAML override
chain as well as winning locations and references. Provenance is queried
for the whole selected graph in one invocation. A repeated framed graph/details
query detects project drift. Exact resolved details come from the provenance
JSON export: ordinary `show` YAML is a display format that can fold strings or
coerce scalar types. Every saved provenance value must match these lossless
resolved details. This is not a filesystem transaction; avoid editing the project
while capturing a snapshot. No build or artifact export is performed.

`bst-key-explain` shows each changed input's before/after value and independently
saved source locations, with transitive variable evidence. Applied conditions are
shown when captured; the full override chains remain hidden until `--history`
is requested. In the TUI, choose **Input sources** for all changed inputs and press
`h` to toggle history. Individual config/vars/env/public section diffs also show
their input sources. Text and the overview are abbreviated; JSON exports all
changed inputs and sources, and `--history` includes their full saved chains.

Sources are supporting evidence, not proof of cache-key or build causality.
Lists are compared as whole inputs, retaining their captured container or member
origins rather than pairing commands by shifted indices. Missing provenance or
history on one side is reported explicitly; added/removed values are distinguished
from JSON null. A change only in YAML location/history does not create a resolved
input difference or affect `--check`. Field filters still apply. Snapshot-only
diff works without `bst`, project files, or Textual.
Use the same capture mode for both sides. Mixing older YAML-based `--details`
snapshots with lossless provenance snapshots can introduce scalar-type or
whitespace differences from the display encoding; the explanation warns about
this and recommends recapturing both with `--provenance`.

## Data and limitations

This tool uses documented `bst show` fields, not private BuildStream APIs. The
installed BuildStream must support `name`, `kind`, `full-key`, `source-info`,
`workspaced`, `build-deps`, and `runtime-deps`. Unsupported output fails explicitly.
No build or track command is run. Explicit artifact pull runs on `p` in the
artifact viewer and downloads from configured artifact remotes. Source checkout
runs only when requested with `f` or **Load source files**, and can fetch missing sources. Project loading can
still require junction sources and plugin configuration; cache queries may follow
BuildStream settings.

Source comparison uses plugin-provided `source-info`; plugins do not necessarily
expose exact refs. Empty provenance is stored as null (unavailable), which also
covers elements without sources. Unresolved keys are null. A key change alone is
not interpreted as an upstream version change. Workspace content is not captured;
only workspace presence is recorded. Artifact contents and sizes are not compared.

Basic snapshots use `format_version: 1`. `bst-snapshot --details` writes version 2
with a separate, validated per-element `details` map. `bst-snapshot --provenance`
writes version 3 with an additional `provenance` map covering exactly those nodes.
All three versions are readable. Provenance entries, reference coverage, and
resolved values are validated when the provenance section is loaded.
Snapshots contain canonical targets, metadata (bst version, project
options and strict mode), a map of nodes keyed by full junction-qualified name,
and typed directed edges. Basic/detailed snapshots have no timestamps or absolute
project paths; provenance snapshots retain filenames as supplied by BuildStream.
Unknown format versions and dangling edges are rejected. Treat snapshots as project
data: source provenance may contain URLs and other plugin-provided information.

## Troubleshooting

| Symptom | Action |
| --- | --- |
| `bst` is missing or a live project fails to load | Check `command -v bst` and `bst -C /path/to/project show app.bst` in the same terminal; verify project plugins and options. |
| `browse requires a terminal` | Run it directly in a terminal; use `snapshot` and `diff` for scripts and CI. |
| Element actions are unavailable | Snapshot mode contains graph data only. Reopen the live project to inspect files or build configuration. |
| An artifact is missing | Open the artifact viewer and press `p` to pull it from configured remotes; the viewer does not build it. |
| Source files are not shown | Use an existing workspace or press `f` in the source viewer to request a temporary checkout. |
| A diff contains many cache-key changes | Use `--ignore-fields key` or `--structure-only`, according to the comparison you need. |

## Development

From the repository root, in a development virtualenv:

```sh
python -m pip install -e './contrib/bst-tools[test,cas,elf,tui]'
python -m pytest -c contrib/bst-tools/pyproject.toml contrib/bst-tools/tests
# Opt in only with a working bst and buildbox-casd installation:
BST_TREE_TEST_LIVE=1 python -m pytest -c contrib/bst-tools/pyproject.toml contrib/bst-tools/tests
```

See the [graph benchmarks](benchmarks/README.md) for measurements on
1k, 10k and 50k elements and commands for running against your own snapshots.

[Import checks](tests/tree/test_imports.py) cover the full wheel, including
imports inside functions. The [Python API](API.md) calls the same graph,
lint and optimization functions as the CLI. Review screens share
[offline plan and cache calculations](src/bst_tools/tree/review_analysis.py).
Run the boundary checks with
`python -m pytest tests/tree/test_imports.py tests/core/test_boundaries.py`
from `contrib/bst-tools`.

The implementation separates graph queries (`graph_query.py`), presentation
(`graph_render.py`), command arguments (`headless.py`), browser startup
(`browse.py`), public BuildStream CLI
queries (`adapter.py`), graph validation and snapshots (`model.py`), comparison
(`diff.py`), change evidence (`explain.py`, with compact build-input reachability
in `keygraph.py`), target-relative semantic comparison (`semantic.py`), and
terminal navigation (`tui.py`, `diff_tui.py`, `semantic_tui.py`, and `closure_tui.py`). Element inspection lives in
`inspection.py` and `inspection_tui.py`. Snapshot and noninteractive diff commands
do not import Textual. Each interactive inspection owns a cancellable command runner and its
temporary exports; late background results cannot update a closed viewer.

Tests cover parsing, snapshots, comparison filters, scoped graphs, cycles,
headless navigation, inspection, cancellation, and temporary-file cleanup.
Live tests exercise a real project and artifact exports. They use an explicit
Linux/aarch64 sandbox target without executing target binaries. On macOS,
`buildbox-casd` may require a higher file-descriptor limit such as
`ulimit -n 4096`; projects may also need an explicit `sandbox.build-arch`.

Artifact file comparison, ABI reports, diffoscope and Bloaty are provided by the
[bst-diff](docs/diff.md) command.

## Headless queries and inspection

The headless graph and inspection commands run without a TTY or Textual.
They default to plain text. `--format json` produces one JSON document on stdout.
BuildStream diagnostics and errors go to stderr. Exit statuses are 0 for a
successful query (including an empty result), 2 for errors and 130 for cancellation.

```sh
bst-print app.bst sdk.bst -C /project --scope build
bst-print app.bst -C /project --match llvm --format json
bst-rdeps lib.bst app.bst sdk.bst -C /project --format json
bst-rdeps lib.bst app.bst -C /project --direct
bst-paths lib.bst app.bst -C /project --scope run --format json

# Offline queries need neither bst nor the original project:
bst-print --snapshot graph.json
bst-rdeps lib.bst --snapshot graph.json --format json
bst-paths lib.bst --snapshot graph.json
bst-snapshot app.bst -C /project | bst-print --snapshot - --format json
```

Live queries require explicit graph roots (`TARGET...`), with repeated
`--option NAME VALUE` and strict mode. Offline `--snapshot FILE` replaces those
roots and cannot be combined with live targets, `-C` or project options. `-` reads
stdin. An `ELEMENT` query uses its exact name in the loaded graph, including any
junction qualification. An unknown element is an error. An element excluded by
`--scope` produces an empty result with `in_scope: false` in JSON.

Scopes match the TUI: `all` includes the complete loaded graph; `run` follows
runtime dependencies; `build` includes each root's direct build dependencies and
their runtime closure, retaining the roots themselves. `rdeps` is limited to the
selected roots' loaded graph and scope; it does not discover consumers elsewhere
in the project. Its default is transitive; `--direct` includes only immediate
consumers and edges to the queried element. `paths` returns one shortest path per
reachable root, with deterministic choices when several paths are equally short.
It does not enumerate every possible route. `tree --match TEXT` searches names
case-insensitively and retains matching nodes plus ancestor context. Shared
subtrees and cycles are expanded once in text output.

Query JSON uses its own `format_version: 1` and `query` field. `tree` and `rdeps`
include `roots` and a flat `graph` object (`nodes`, `edges`, metadata and any saved
details); the edge direction remains **consumer → dependency**, even for `rdeps`.
`rdeps.consumers` excludes the queried element itself. `paths.paths` contains
`target`, `nodes` and typed `edges` for each witness. Empty query graphs are valid
results, not snapshots to pass back to `bst-browse --snapshot`. Use `bst-snapshot` to
produce a complete portable graph.

### Saving and replaying graph queries

Use the same question on two snapshots, even if their default targets differ.

```sh
bst-paths lib.bst --snapshot before.json --scope build --save-query paths.json
bst-paths --snapshot after.bstsnap --replay-query paths.json --json
```

`bst-print`, `bst-rdeps`, `bst-paths`, `bst-path`, `bst-chains` and
`bst-rebuild-select` can save a live or offline query. The command still
prints its usual result. The [query file](API.md#saved-graph-queries)
records the resolved roots, scope and command-specific arguments. Keep
the full snapshot separately.

Replay with the same command and an explicit `--snapshot`. Omit positional
arguments and query options. You can change the output format or supply
fresh `--build-history` for rebuild estimates. A missing root or element
is an error. A changed path is a fresh result under the usual exit rules.

For example, suppose A and B are roots and both A → B and B → C are build
edges. A tree can display both edges. Only B reaches C in build scope
because the second step from A would need a runtime edge.

### Inspecting elements

```sh
bst-inputs app.bst -C /project --format json
bst-source-files app.bst -C /project --format json
bst-source-files app.bst -C /project --files --path .config
bst-source-files app.bst -C /project --checkout --files --path app/main.c
bst-artifact-files app.bst -C /project --path usr/share/app.conf --format json
bst-artifact-files app.bst -C /project --pull --format json
```

`bst-inputs` returns structured effective `config`,
`vars`, `env` and `public` data, without executing build commands. `bst-source-files`
returns provenance and workspace location. `--files` lists a workspace, including
hidden files; symlinks are listed with targets but not traversed. `--path` previews
an exact relative regular-file path without following links. Without an open
workspace, request `--checkout` explicitly to create a temporary source checkout
with build scripts. It may fetch sources; scripts are not executed, and the
checkout is removed after success, error or cancellation. `--checkout` also lets
you request a temporary checkout when a workspace is open; JSON identifies the
chosen origin without presenting a removed temporary path as a persistent workspace.
Paths are relative to the listed tree. A temporary checkout preserves BuildStream's
layout: sources live under the normalized element directory (for example,
`app/main.c`) and generated build scripts live at the checkout root. Run `--files`
first to discover exact paths, especially for junction-qualified elements.

`bst-artifact-files` lists the selected artifact's paths and long metadata, with no
automatic pull. `--pull` explicitly downloads only this element without its
dependencies before listing. `--path` exports a temporary artifact tar for preview
without integration or builds; checkout may retrieve missing data through
configured artifact remotes. Archive links and special files are not followed.
The temporary archive is removed when inspection finishes. `--checkout` is valid
only for sources, and `--pull` only for artifacts.

Inspection JSON also uses `format_version: 1`, with `query: "inspect"`, `element`
and `section`. Preview objects contain `path`, `text` (null for binary content),
`binary`, `truncated` and `limit_bytes`; truncation never needs to be inferred
from human-readable text. `--limit BYTES` defaults to 256 KiB. Source listings have
structured type/mode/size fields; artifact listings preserve BuildStream's long
metadata in `details`, alongside `path` and `directory`.

The graph query and inspection commands accept `--timeout SECONDS` (default 120 per bst invocation)
and `--output-limit BYTES` (default 32 MiB per captured stream). Overflow is an
error rather than a silently partial graph or inspection. Cancellation and timeout
terminate the owned subprocess group. Saved graphs use separate
[snapshot read limits](#snapshot-read-limits). The number of source files
listed locally is unbounded.

### Path between two elements

```sh
bst-path app.bst lib.bst -C /project
bst-path tool.bst lib.bst --snapshot graph.json
bst-path tool.bst lib.bst --snapshot graph.json --scope run --format json
```

`path FROM TO` finds one shortest directed path, following consumer-to-dependency
edges. Both endpoints may be any exact element names in the graph, including
junction-qualified names; FROM need not be a snapshot root. Live mode loads both
endpoints and their dependencies. Snapshot mode also accepts `--snapshot -` for
stdin, and cannot be combined with `-C` or `--option`.

Unlike `paths`, which queries all saved roots, `path` applies `--scope` relative
to FROM: `all` follows all dependencies, `run` follows runtime dependencies, and
`build` follows direct build dependencies and their runtime closure. Equal-length
routes are selected deterministically. Cycles are safe; identical endpoints
produce a one-node path. JSON includes `source`, `element`, and a `paths` list
with ordered `nodes` and typed `edges`. Exit status is 0 when a path exists,
1 when no path exists in the selected scope, and 2 for errors such as an absent
element. An empty `paths` list represents no path.

### Snapshot timeout

`snapshot` defaults to **300 seconds (5 minutes) per bst invocation**, including
detail, provenance and history capture. Override it with `--timeout SECONDS`:

```sh
bst-snapshot app.bst -o graph.json --timeout 600
```

## Artifact and closure sizes

```sh
bst-du product.bst sdk.bst -C /project --scope run --format json
bst-du product.bst -C /project --check-max 100000000
bst-du --archive app.bst app.tar --archive runtime.bst runtime.tar
bst-du --snapshot graph.json --archive app.bst app.tar --archive runtime.bst runtime.tar
```

`size` reads each selected artifact once, hashing regular contents in a temporary
checkout tar without integration or builds. Live checkout may retrieve missing
data from configured artifact remotes. Optional direct CAS mode uses the shared
persistent index instead of exporting tar files (see below).
`--scope` defaults to `run` and matches the graph browser, retaining roots in build
scope. Offline archives can be independent roots, or associated with exact element
names in a saved graph. Missing archives/failed exports are explicitly incomplete;
unknown totals are null, with separate `known_file_bytes` partial counts.

### Offline size evidence

Run the first two commands on the trusted build worker for each revision.
Choose a fresh directory each time. The last command can run on a machine
with only the base wheel, the saved graph and the export directory.

```sh
bst-snapshot image.bst -o before.json
bst-du image.bst --export-dir before-export --json > before.live.json

bst-du --snapshot before.json --export-manifest before-export/manifest.json --json > before.du.json
```

Live checkout checks the key around each export. `--export-dir` saves
numbered tar files and publishes `manifest.json` only after complete
coverage. It requires live checkout. Unset `BST_CAS_DIRECTORY` first
if it selects CAS by default. For direct CI comparisons, the live JSON
already carries the checkout evidence.

Offline import requires the same targets and scope. It checks the exact
set of measured elements, their full keys and the size and SHA-256 of
each tar. It scans one verified private copy at a time. Allow temporary
space for the largest tar. Use `--archive` separately for archives
without a trusted manifest.

Keep the snapshot, manifest and reports in trusted CI storage. The digest
detects a swapped archive against a trusted record. These files are
unsigned and anyone who can rewrite the manifest or the lint inputs can
fabricate matching evidence.

### Reading the size totals

Each element reports its own logical regular/hardlink file bytes and the closure
inside the selected visible graph. Shared dependency elements are counted once
per closure and once in the total. For each requested root, `exclusive` excludes
elements also reachable from another requested root. `content_unique_bytes`
deduplicates full-file SHA-256 content, including identical files in different
artifacts. This is not CAS-chunk/compression usage, reclaimable disk space, the
size of an integrated/staged rootfs, or filesystem block usage. Directories,
symlink bodies and archive headers are excluded. These distinctions also appear
in the versioned JSON report. `--check-max BYTES` exits 1 only for a complete total
above the budget; incomplete/error exits 2. Normal success exits 0.

For example, if both `product.bst` and `sdk.bst` depend on `lib.bst`, each
closure includes the library and neither root counts it as exclusive.
If each root instead ships its own copy of the same file, both paths
count towards their respective exclusive sizes. The total counts both
paths and the content-unique total counts the bytes once. For local CAS
storage by package, use [bst-cas explore](docs/cas.md#explore-retained-packages).

A single multi-target invocation reuses work along shared dependency
chains. For `--scope build`, each target starts with its build dependencies
and follows runtime edges thereafter, even when the path revisits a target.
Large incomplete reports can still repeat missing names in many closures.
See the [size benchmarks](benchmarks/README.md#multi-target-artifact-sizes).

For binary growth attribution, use [bst-diff --bloaty](docs/diff.md).

## Configuration provenance

```sh
# From this checkout, install just the private backend for an existing installation of the graph tools
./contrib/bst-tools/install-provenance.sh
bst-origin app.bst -C /project --path /env/CFLAGS
bst-origin app.bst -C /project --path /config/build-commands --format json
bst-origin app.bst -C /project --option debug True --path /vars/flags
bst-origin app.bst -C /project --history --path /env/CFLAGS
bst-origin app.bst -C /project --history --path /config/build-commands --format json
"${XDG_DATA_HOME:-$HOME/.local/share}/bst-tree/provenance/bst-provenance" show --deps none --provenance app.bst > origins.json
bst-origin --from-report origins.json --path /env/CFLAGS --format json
```

`origin` follows a value to its winning composed YAML location, then follows
`%{variable}` references transitively through the variable definitions. Pointers
use RFC 6901 escaping (`~1` for `/`, `~0` for `~`); a pointer can select a whole
subtree such as `/config/build-commands`. Multiple `--path` options are supported.
`--no-follow` shows only the selected entries; default selection includes all
entries. `--from-report` works without BuildStream, and an optional element name
selects one element from a multi-element report. It cannot be combined with live
project arguments. Missing requested fields are errors rather than empty evidence.

The fork's new `bst show --provenance` is the backend JSON interface. It supports
normal dependency selection, ordering, exclusions, project options and junctions,
and is incompatible with `--format`. It captures raw composed nodes only during
explicit provenance queries, before variable expansion, so normal builds and
existing `bst show` output do not pay the cloning cost. This is a small core
extension because the ordinary resolved `bst show` YAML has already lost source
locations; the frontend does not guess origins by searching `.bst` files.

The installer creates a private virtual environment under
`${XDG_DATA_HOME:-$HOME/.local/share}/bst-tree/provenance`, installs
BuildStream 2.8.2, and compiles the checkout's native history extension.
It requires Python 3.10+, Python development headers and a C compiler.
The private environment includes `buildstream-plugins==2.7.0`,
`buildstream-plugins-community==2.3.0`, and `requests==2.33.1`.
Install additional project-specific plugins with that directory's `venv/bin/python -m pip install`.
If the base Python was removed and the private interpreter no longer starts,
the installer moves the old venv into a `venv-backup.*` directory and rebuilds
`venv`. Reinstall any additional project-specific plugins in the new environment.
Rerun the installer after updating the checkout. The system `bst` stays on its
original version. If the private backend is absent, live provenance uses
the [ordinary query selection](docs/core.md#choosing-buildstream) and
requires a patched executable supporting the requested extensions.
Remove the private directory to uninstall the backend, including its plugins and overlays.

Every report has `format_version: 1`, `query: "input-provenance"` and `elements`.
Entries contain the RFC 6901 `path`, unexpanded composed `raw`, resolved `value`,
`value_available`, `origin` (file, display, 1-based line/column, synthetic marker)
and variable `references`. The wrapper adds requested paths, selection/evidence
markers and any unavailable references. Generated/synthetic nodes have null
file/line/column; unavailable resolved values are explicitly marked. Reports
include effective environment/configuration values and should be handled like the
project's other configuration dumps.

The default view describes **winning composed values**. Add `--history` to
capture actual applied definition lineage in the native YAML composition engine:
project/plugin defaults, includes, element overrides and applied conditional
fragments keep their source file, 1-based line and column. Scalar steps are marked
`overridden` or `effective`. List containers also appear as entries: their history
records ordinary list replacements and explicit `(=)`, `(<)` and `(>)` directives;
steps still contributing to a final list are marked `contributes`. Applied
conditions carry their expression and the condition's own YAML location.

History is opt-in and starts before configuration/project loading. Normal loads
retain no history or node references. It requires **rebuilding this fork's native
`node` extension**, in addition to updating its Python modules; updating bst-tree
or copying only the Python files is insufficient. Ordinary winner-only queries
remain available without requesting history. Generated scalar assignments are
explicitly synthetic, even where BuildStream internally inherits old coordinates.

```sh
"${XDG_DATA_HOME:-$HOME/.local/share}/bst-tree/provenance/bst-provenance" show --deps none --provenance --history app.bst > history.json
bst-origin --from-report history.json --history --path /env/CFLAGS
```

History reports add `history_available: true` and per-entry `history` arrays with
raw definitions/directives, origins, operation, state and optional applied
conditions. `--history --from-report` fails explicitly if the requested history
was not captured. Without `--history`, the wrapper omits the extra history fields
and keeps its compact view. Old definitions are shown as raw inputs, not as
hypothetical resolved values; reference following uses the effective definition.

Definition precedence is not a build-execution trace or a reconstruction of every
assignment: inactive branches are not applied, and direct plugin/internal
mutations outside the observed composition/generated-assignment operations are
not reconstructed. Values removed entirely from the effective configuration have
no selected winning path in this report.

Raw values preserve pre-variable-expansion content after YAML
composition, not source quoting or original file formatting. Variable links are
expansion evidence, not proof that a compiler executed those flags, nor a trace
of transformations inside element plugins. Project includes may require junction
source retrieval during loading; no artifact checkout, build, source checkout or
integration commands are requested by the provenance query.

All output is headless text or JSON. Normal success exits 0; invalid inputs,
unsupported backends and unavailable referenced evidence exit 2, interruption 130.
The existing per-command timeout and output bounds apply. Native backend tests
compile the real node extension and cover composed includes, overrides, conditional
options, list directives, generated assignments, references, observer cleanup and unchanged
ordinary `bst show`; CI tests the fork's pure Python changes against the released
BuildStream compiled runtime on Python 3.10/3.14.


## Shared CAS index

Use [bst-cas explore](docs/cas.md#explore-retained-packages) to find packages
with many retained versions or large build trees, across all local projects.

```sh
bst-cas explore --sort keys --top 20
bst-cas explore --inventory before.jsonl
# After the build on this worker
bst-cas explore --compare before.jsonl --all
```

The default ranking measures extra distinct bytes across variants. The
[private inventory](docs/cas.md#compare-before-and-after-a-build) also
reveals changed trees under retained keys, new keys with identical
installed output and changes in exclusive bytes. If the refs change
during a scan, `explore` reports detected changes as incomplete (exit 2)
and suppresses the comparison. Retry with the last complete baseline.
Check actual repeat builds with [bst-cache-audit](#auditing-cache-efficiency).

For [offline turnover](docs/cas.md#rank-cache-turnover-offline), export
complete observations with increasing capture numbers on one worker.
Use `--sort new` to find packages gaining file content that was absent
from the previous sample across all packages. Use `--sort present` for
frequency of presence. `--sort incoming` includes files that other
packages already referenced.

```sh
bst-cas explore --worker linux-01 --sequence 1 --observation 01.jsonl
# After the build
bst-cas explore --worker linux-01 --sequence 2 --observation 02.jsonl
bst-cas turnover 01.jsonl 02.jsonl --sort new --top 10
bst-cas turnover 01.jsonl 02.jsonl --sort changed --pattern '*llvm*'
```

`--sort changed` ranks packages by changes to selected trees under
retained strong keys. A rename or a mode change can show up even with
zero new file bytes. Use the same `02.jsonl` and a reported key with
[`bst-sbom --cas-variant` or `bst-review`](docs/release-scope.md#follow-a-cached-variant)
to inspect matching release declarations offline.

Install the [CAS extra](docs/cas.md) and select the local BuildStream CAS.

```sh
python -m pip install './contrib/bst-tools[cas]'
export BST_CAS_DIRECTORY="${XDG_CACHE_HOME:-$HOME/.cache}/buildstream/cas"
bst-du product.bst --format json
```

`--cas-directory DIR` also enables CAS mode; `--cas-index FILE` or
`BST_CAS_INDEX` chooses the shared SQLite database. Its default location is
`XDG_CACHE_HOME/bst-cas/index.sqlite3`. Trees are reused by artifact files digest;
current owners come from the live project. Missing or garbage-collected objects
remain explicit errors/incomplete coverage. CAS mode does not pull artifacts,
run integration or modify the BuildStream cache.

`bst-du` uses logical file sizes and SHA-256 CAS
digests for content uniqueness; it does not measure compressed or reclaimable
CAS disk space. `coverage.cas_index` includes reuse statistics. Offline archive
inputs and artifact comparison continue to use their existing archive readers.

### Plain dependency chains

```sh
bst-chains app.bst lib.bst -C /project
bst-chains app.bst lib.bst --snapshot graph.json
bst-chains app.bst lib.bst --snapshot graph.json --max-chains 10000
```

`chains FROM TO` prints simple directed dependency paths, one per line, without
headings or tree decoration:

```text
app.bst -> mid.bst -> lib.bst
app.bst -> tool.bst -> lib.bst
```

Unlike `path`, this includes longer alternative routes. Nodes never repeat within
a chain, so cycles do not produce infinite output. Routes have deterministic
lexicographic traversal order, not length order. The default limit is 1000 chains;
`--max-chains N` changes it. If more chains exist, the command prints the bounded
result, warns on stderr and exits 3. JSON (`--format json`) includes `paths`,
`max_chains` and `truncated`. Exit 0 means complete results, 1 means no chain
(empty text stdout), and 2 means an error. Scope, project options, exact element
names and snapshot/stdin input work as for `path`.

### Rebuild selection for one target

```sh
# Unique elements on ALL image -> vfs paths, dependencies first:
bst-rebuild-select image.bst vfs.bst -C /project
# vfs.bst somepkg.bst image.bst

# Show the corresponding chains:
bst-chains image.bst vfs.bst --snapshot graph.json
# image.bst -> somepkg.bst -> vfs.bst

bst-rebuild-select image.bst vfs.bst --snapshot graph.json --format json
```

`rebuild TARGET CHANGED` selects the union of dependency paths from TARGET to
CHANGED, including both endpoints. It excludes unrelated branches of the image,
consumers outside that target, and dependencies below CHANGED that are not on a
selected path. Shared intermediates appear once. The default `--format elements`
is a space-separated, shell-quoted list for pasting after `bst build`, ordered
with dependencies before consumers. It does not enumerate paths to build this
list, so graphs with many alternative routes do not cause exponential output.
Cycles within the selected subgraph are errors; unrelated cycles are ignored.

`bst-chains` prints routes in consumer-to-dependency direction with a separate
`--max-chains` limit and exit-3 truncation behavior. `bst-rebuild-select --format json` includes
`target`, `changed`, `elements`, typed `edges`, and `cache_checked: false`. No connection gives empty text stdout
and exit 1; an unknown endpoint gives exit 2. Live mode, saved snapshots, stdin,
project options and `--scope` are supported as for `path` (default scope: `all`).

This is a **structural candidate selection**, not a cache-aware build plan.
It includes runtime as well as build dependencies in the default scope and does
not inspect whether artifacts are already current. BuildStream `--no-strict`
may reuse an existing weak-key artifact even when that element is explicitly
listed in `bst build`. Pasting this list into that command therefore does not
force rebuilding the selected elements. The command does not delete artifacts,
modify dependency strictness or launch builds. Missing dependencies outside the
selection can still require building when BuildStream executes a build.

### Finding expensive dependencies

`bst-optimize` ranks work across the union of the selected roots. It reads a
live strict graph or a snapshot (including `-` for stdin). It never edits YAML,
removes artifacts, or runs a build. A snapshot needs no saved cache state.
Use comparable [build history](#estimating-rebuild-time) to rank by the sum of
known per-element medians. Without timings, the ranking uses job count.

```sh
bst-optimize image.bst sdk.bst -C /project -o arch aarch64 --top 5
bst-optimize --snapshot graph.json --build-history timings.json --explain llvm.bst
bst-optimize --snapshot graph.json --target image.bst --all --format json
```

The report contains three independent sections.

| JSON field | Question answered |
| --- | --- |
| `rebuilds` | If this dependency's strict key changes, which jobs might need rebuilding? The count includes the dependency itself and its transitive build consumers, each once. Use `--explain ELEMENT` to list them. |
| `cuts` | Which jobs would disappear from a cold build if this entire edge were removed? Only edges that disconnect jobs appear. Other routes and separately requested roots protect shared dependencies. |
| `redundant` | Does another path preserve a declared role? Each entry gives the role, an alternative path and the YAML origin when captured. The path starts with that role and continues through runtime dependencies, as in `bst-lint`. |

A runtime-only dependency can be staged as part of another element's build
inputs. For example, if an image builds against a tool and the tool runs
against a library, a key change to the library can affect the image without
rebuilding the tool. A direct edge with an alternative path can still carry
configuration. Review the declaration before changing it. Removing an
edge in `cuts` can remove required functionality.

The top ten rows of each section are shown by default. `--top N` changes
this limit and `--all` removes it. Summary counts and `--check` use every
row. With `--check`, potentially redundant roles in the original graph
produce exit 1. Otherwise success exits 0. Invalid inputs and cycles
reachable from selected roots exit 2.

#### Reviewing dependency simplifications

```sh
bst-optimize image.bst -C /project --suggest --provenance
bst-optimize --snapshot graph.bstsnap --suggest --all --format json
bst-optimize --snapshot graph.bstsnap --suggest-build app.bst --top 3 \
    --build-history timings.json --jobs 4 --explain lib.bst
```

Use `--suggest` for a cleanup that preserves reachability in each role.
The tool groups redundant roles by declaration, proposes whole edge removals
first and then lists changes to dual-role edges. For example, if `app.bst`
builds against `tool.bst` and the tool runs against `lib.bst`, the tool
provides a build path from the app to the library. A direct `build/run`
dependency on the library can become `run` if that runtime role is still
needed. For every role removed, the tool checks a replacement path in the
**final graph after all displayed edits**. A build path must start with
a build edge and continue through runtime edges. Removing redundant roles
preserves the cold job set. It can still affect plugin configuration,
staging order or cache keys. Check those details before editing YAML.

Use `--suggest-build CONSUMER` to investigate a different question.
Which inputs would that element lose, and how much work could disappear,
if you dropped a direct build dependency? This mode considers each direct
build role, retaining any runtime role on the same edge. It ranks candidates
by known exclusive cold work and then by job count. The consumer must be
reachable from a selected target. **These hypotheses can break the build.**
The graph alone cannot establish whether a build command needs a tool or
header. A lost input can remain reachable elsewhere in the graph.
Use [`--trace`](#simulating-unobserved-build-roles) to filter this list
by recorded usage before applying `--top`.

Both modes accept one live graph or snapshot. Use `--provenance` with the
private backend for live source locations, or reuse a snapshot captured with
`bst-snapshot --provenance`. A missing location stays unknown. Neither
mode writes project files. Use the printed `--remove-edge` or `--remove-role`
arguments in a separate invocation to simulate a subset or a custom batch.

- `suggestions.total` counts candidates before the limit. `--top N`
  selects up to N **edits** for simulation, with both roles on a single
  edge grouped together in `--suggest`. `--all` includes all candidates.
  `--check` still checks redundant roles in the original graph.
- Each entry in `suggestions.edits` includes the original target path,
  declaration origin, removed and remaining roles, and the alternative
  paths in the combined graph. In build review a null path means that
  role is lost. Each edit's `savings` and `lost_build_inputs` (build review)
  describe that edit alone, compared with the unmodified graph.
- `scenario` compares the full displayed batch to the original graph,
  including cold jobs, critical path and optional worker schedule.
  `suggestions.lost_build_inputs` lists inputs lost by the consumer after
  the batch. Two tools can share a library that disappears only when both
  are removed. Never sum individual savings. An empty batch has no `scenario`.

Build review replays each displayed edit independently. Keep `--top` small
on wide graphs. With incomplete timing data, compare job counts and check
the reported coverage before drawing conclusions about elapsed time.

#### Simulating a change

```sh
bst-optimize --snapshot graph.json --build-history timings.json \
    --explain lib.bst --remove-role app.bst tool.bst build --jobs 4

bst-optimize image.bst sdk.bst --build-history timings.json \
    --remove-edge image.bst debug.bst --remove-edge sdk.bst debug.bst
```

Repeat `--remove ELEMENT`, `--remove-edge FROM TO` or
`--remove-role FROM TO build|run` to evaluate a combined edit in memory.
Individual savings can overlap. Two cuts that each save nothing can
together eliminate a shared job. The `scenario` section re-evaluates
the selected targets using the [cold planner](#planning-local-builds)
with `--deps run`. A role change can shorten the critical path while
retaining every cold job. With `--explain`, `rebuild_avoided` reports
which jobs drop out of the specified key-change scenario.

`covered` counts measured jobs. `known_seconds` is a subtotal when samples
are missing, and `serial_seconds` stays null without full coverage.
A measured zero is valid. The critical path and optional `--jobs` schedule
require full timing coverage on both sides to report a difference.
Negative savings indicate a longer schedule. Estimates reuse historical
job durations, so changed build commands, actual cache hits, remote pulls
and competing workloads can change the observed result. Verify a proposed
edit with a fresh snapshot and [a build log](#checking-a-prediction-against-a-build-log).

#### Recurring rebuild costs

Use `bst-optimize --series` to prioritize dependencies over a week or month.
Save a snapshot after each revision of interest, using consistent project
options and the same BuildStream version. For example, run the first two
commands in CI and collect the dated files in one directory.

```sh
mkdir -p snapshots
bst-snapshot image.bst sdk.bst --details -o "snapshots/$(date -u +%Y-%m-%dT%H%M%SZ).json"

bst-optimize --series snapshots/*.json --days 7 --build-history timings.json --top 5
bst-optimize --series snapshots/*.json --days 30 --target image.bst \
    --build-history timings.json --explain lib.bst --remove-role app.bst tool.bst build --format json
```

Supply at least two strict snapshots, oldest first. Without `--days`, arbitrary
filenames work. The optional window starts N calendar days before the last
`YYYY-MM-DD` filename prefix, inclusive. The first snapshot inside the
window is the baseline. The report shows the actual span, without extrapolating
missing observations or reading file modification times. Use `--target` for
a common subset when the recorded roots differ.

Every consecutive pair contributes one interval. A resolved key change counts
once per element across all selected roots in that interval. Returning to an
earlier key counts again. Added, removed and unresolved elements are reported
separately. The JSON report has two independent rankings.

- `rebuilds` shows how often a dependency changed among comparable intervals
  and which work could have been avoided if its key had stayed stable. This
  includes the dependency itself. `--explain ELEMENT` lists the corresponding
  jobs and missing measurements by interval, even outside the top rows.
- `build_roles` estimates consumer work that could have been avoided by
  dropping a direct build role while keeping the dependency available.
  For example, a tool changed twice and its only build consumer takes 40 s.
  If that consumer also changed independently once, the role receives 40 s
  of potential savings. Rows absent from the last graph have `current: false`.

Changes propagate through build inputs and their runtime closures. A job
is credited to a candidate only if every observed trigger passes through it.
Observed local edits, changed declarations and uncertainty about staged keys
or runtime membership can prevent attribution. Capturing `--details` helps
identify independent changes. Plugin internals and workspace contents can
still hide other causes.

Rankings can overlap. Use repeated `--remove`, `--remove-edge` or
`--remove-role` for a combined estimate. Each interval replays applicable
edits on its ending graph, including jobs that become unreachable.
Edits missing from every ending graph are errors. No project files change.

Rankings use the sum of available job medians from `--build-history`, then
job count. Missing timings leave `serial_seconds` null. The estimates cover
serial work associated with key changes. Actual builds depend on cache hits,
pulls and scheduling. The model omits the initial cost of editing declarations
and cannot establish functional safety. `--jobs` and `--check` apply only
to single graphs.

### Tracing local builds

For a failed observer, use [bst-doctor](docs/doctor.md) on the same worker.
`bst-doctor --probe --trace run.jsonl -o doctor.json` tests a disposable
project and summarizes the original journal without exporting raw paths.
Omit `--trace run.jsonl` if no recording survived.

`bst-trace` runs a real strict, non-interactive `bst build`. Live recording uses private
BuildStream 2.8.2 hooks on Linux. Install the trace extra and any project
plugins in the **same Python environment** as the command. From the
repository root, use

```sh
python3 -m pip install './contrib/bst-tools[trace]'
```

On Linux the [pipx installer](docs/core.md#private-strace-wheel-on-linux)
includes live tracing by default. Update with `./contrib/install-bst-tools.sh --force`
and include `--plugins FILE` for the required project plugins. Offline replay needs only the base
wheel. It never imports BuildStream or runs a build.

```sh
# Use a fresh output path outside the project's local source directories.
bst-trace -C /project --option arch aarch64 -o run.jsonl image.bst
bst-trace --replay run.jsonl
bst-trace --replay run.jsonl --element lib.bst --format json
bst-trace --replay run.jsonl --snapshot graph.json --format json
```

The default records staging, shell or tool requests, execution actions
and cache decisions. It leaves the build commands unchanged. Use
`--config FILE`, `--deps run|build|all|none`, repeated `--option NAME VALUE`
and `--retry-failed` to select the build. The output file must be new.
Use `--format json` for the summary on stdout. Build progress goes to stderr.

For a trusted local project, enable syscall tracing on a build that will
actually execute. The default pipx installation includes a private tracer.

```sh
bst-trace -C /project --syscalls -o observed.jsonl app.bst
bst-trace --replay observed.jsonl --element app.bst
```

Before scheduling a local build, both `--syscalls` and `--file-access`
run a [disposable permission check](docs/doctor.md#trace-preflight).
It needs the private or system tracer even when a project stages its own.
A failed check stops the build with a replayable journal and zero attempts.
Run `bst-doctor --probe` on that worker. For staging evidence alone, use
`bst-trace -o staging.jsonl app.bst` without either tracing flag.

Project actions prefer the sandbox's `strace`.
If it is absent from the sandbox PATH, bst-trace automatically mounts
a temporary copy of the bundled static tracer. When the wheel is absent,
it can instead copy system strace with the loader and libraries found by
ldd. No YAML changes or additional build dependencies are needed.
Both fallbacks require bind-mount support, executable temporary storage
and permission to trace child processes.
Run `bst-doctor --probe` to test the fallback on the same worker.

Use `--no-host-strace` to require the sandbox tool in project actions.
After a successful preflight, an action with missing instrumentation
records gaps and runs the original command.
A runtime failure after launch is preserved without a second execution.
Tracing changes the execution command and can affect timing or the action
digest. Use an isolated cache for experiments. A cache hit cannot yield
new file observations. The command never clears a cache.

For additional evidence, `bst-trace --file-access -o files.jsonl app.bst`
includes syscall tracing and collects positive `read` and `pread64` results
on annotated descriptors, plus successful `access`, `faccessat`, `newfstatat`
and `statx` checks. This mode requires descriptor decoding with `strace -y`
and can be slower. Only matched staged paths and operation names are kept.
File contents are excluded. Data from memory mappings and unmatched paths
can remain invisible. Use the same observer on both sides of CI.

The basic observer reports successful `execve` and `openat` calls on absolute
paths matched against staged files, once per operation, path and action.
An open can be a probe. Reported providers are candidates based on paths.
Integration, symlinks, overwrites and later writes can change the bytes
seen by the process. Multiple staged providers give an unresolved owner.
A cache hit supplies no fresh usage evidence. **Never infer an unused
dependency or a linked library from these events alone.**

The journal is private to the writing user on creation and contains
project element names, keys, artifact references and file paths.
Treat it as project data. Raw shell arguments, environment values and
unmatched syscall paths are excluded. The optional snapshot check requires
strict keys matching each selected attempt and its staged providers.
It cannot verify file contents or unrecorded work. Read the
[format and coverage notes](BUILD_TRACE.md#trace-v1) before using reports in CI.

### After bst-trace

Start with the original JSON Lines journal. All seven commands below run
offline. Replace `app.bst` with a consumer from the attempt list and
`lib.bst` with a dependency you want to review. Use the last two commands
only with a strict snapshot from the same build inputs.

```sh
bst-doctor --trace run.jsonl
bst-trace --replay run.jsonl
bst-trace --replay run.jsonl --element app.bst --json
bst-usage run.jsonl --provider lib.bst --only-unobserved --hints always
bst-usage run.jsonl --consumer=app.bst --file /usr/bin/ld
bst-usage run.jsonl --snapshot graph.json --consumer app.bst --only-unobserved
bst-impact --snapshot graph.json --suggest-build app.bst --trace run.jsonl
```

1. Check the original build exit code, dropped events and attempt list.
   A successful replay can describe a failed build. For a failed start
   with zero attempts, read the original stderr and [check project
   loading](docs/doctor.md#check-a-project) with
   `bst-doctor --probe-project app.bst --check` in a trusted project.
   A `cached` or `pulled` attempt has no fresh syscall evidence. Find a
   recording in which that consumer actually ran.
2. Compare the consumer's attempts separately, including retries. In
   `action 1   execve (executed) '/usr/bin/ld'`, 1 is the first recorded
   sandbox action in that attempt. Multiple commands can share one
   action. The process executed the linker. Which libraries it linked
   remains a separate question.
3. Read the provider rows and the attempt-wide ambiguities separately.
   `unobserved lib.bst` means the observer found no witness for that
   provider. The ambiguous linker may belong to entirely different
   packages. Follow the suggested `--file` command without the provider
   filter. If `binutils.bst` and `lld.bst` staged that path before the
   event, both are candidates. A later stage cannot change that observation.
   Check the numbered owners and artifact references for each attempt.
   With hints enabled, `bst-trace` and `bst-usage` suggest queries for
   up to three distinct consumer and path pairs. For additional paths,
   substitute the exact absolute path in the same command.
4. Check [snapshot compatibility](#when-trace-evidence-is-comparable).
   Without a snapshot, stop at staged-file evidence. Missing context or
   conflicting options withhold suggestions. A key mismatch rejects the
   query. Recover the original snapshot or capture a new matching pair.
5. Simulate the eligible direct build roles together. For example,
   `lib.bst   build+run -> run` preserves the runtime role. Check surviving
   paths through other tools. Validate any proposed edit with a clean
   rebuild and tests before changing the project.

### Diagnosing a failed build

Recording runs the project's configured commands, including installation.
Replay reads the saved journal offline. A successful replay can describe a
failed build. Check the original `exit_code` and each attempt's status.
A trace stores neither raw shell commands nor the task log.

```sh
# Start with the journal. This does not rebuild anything.
bst-trace --replay ../run.jsonl --hints always
# Use the failed element from the report and the original project options.
bst --strict artifact log docs.bst
bst-inputs docs.bst
```

Look for the first error in the task log. For example, `make install docs`
requests two goals. If `install` succeeds and `make` reports
`No rule to make target 'docs'`, check the configured install commands,
working directory and generated Makefile. A printed command alone cannot
identify the failed goal. A log is available only if the matching artifact
and its logs are cached. Use the same project, configuration and options
when looking it up. Hints omit project option values.

| Recorded gap | What to check |
| --- | --- |
| `cached-failure` | BuildStream reused a failed result. No new build command ran for this attempt. |
| `missing-command` | Check whether the required executable is staged in the sandbox. |
| `sandbox-command-failed` | Read the task log for the command error. If tracing used strace, compare with a fresh build without the observer. |

If there is no recorded failed element, inspect the original stderr for
startup or project errors. Older traces may only say `failed`. To deliberately
run another build, use a **new output path** and request more task log lines.

```sh
bst-trace --retry-failed --error-lines 80 -o ../retry.jsonl image.bst
```

`--error-lines` is passed to BuildStream for live recording only. The log
may contain private build details. Inspect it before sharing.

## Reviewing build dependency usage

Run `bst-usage` offline on a **JSON Lines journal** from `bst-trace`.
The optional strict snapshot adds declared build dependencies and paths.
Generate it with the same project, options and inputs as the trace.

```sh
bst-snapshot app.bst -o graph.json
bst-trace --syscalls -o run.jsonl app.bst
bst-usage run.jsonl --snapshot graph.json --consumer app.bst
bst-usage run.jsonl --snapshot graph.json --consumer app.bst --only-unobserved
bst-usage run.jsonl --provider lib.bst --format json
bst-usage run.jsonl --file /usr/include/lib.h
bst-usage - --format json <run.jsonl
```

| Provider status | Meaning for this attempt |
| --- | --- |
| `observed` | An action executed, opened or read a staged file. An open may be a probe. See `inputs` and `file_events` for the exact operations. |
| `via-runtime` | This direct build dependency brings in another provider with an observed path. |
| `unobserved` | Files were staged and other inputs were observed, but this provider had no matching event. Review it in this configuration. |
| `unknown` | The report gives a reason, such as a cache hit, event loss, missing staged files, overlapping paths or an unsupported action. |

`--only-unobserved` narrows the review list. **Trace v1 cannot establish
that removing an edge is safe.** Check `gaps` and `unresolved`, then run
a clean rebuild and tests in a disposable copy. The command never edits YAML,
runs a build or fails CI because a dependency lacks a witness.

If the list is empty, rerun without `--only-unobserved` and inspect
`bst-trace --replay run.jsonl --element app.bst`. For example,
`action 1   relative-path=1, zero-byte-read=3` means one successful
operation had a relative name. It could hide a dependency. The three
empty reads add no evidence either way. The unresolved path leaves
unwitnessed providers `unknown` and suppresses edits for this attempt.
Positive reads remain visible.

A nonzero unresolved count from an old journal also withholds edits.
Record a new trace for [per-action reasons](BUILD_TRACE.md#syscall-coverage).
For baseline CI, update both recordings together.

Without a snapshot the rows describe staged providers only. With one,
`roles` describes the direct build edge, including any runtime role that
must be preserved. A transitive provider has empty roles. `path` gives
one example and `build_roots` lists every direct build input through
which the staged provider is reachable via runtime edges. `supplies` names
observed runtime descendants. Pure runtime declarations alone do not
count as build inputs. Keys must match for the selected attempts and all
their staged providers, including those hidden by output filters.

Use `--file` with an absolute sandbox path to find every provider that
staged it, even when it was never opened. This restricts the displayed
witnesses. Status still covers the entire provider. The JSON field
`attempts[].staged_owners` lists each stage for that path in journal order,
including repeated stages. `after_action` counts action records already
seen in that attempt. Provider filtering keeps this context. As in
`bst-blame`, different owners of one path stay distinct. An input seen
before an overlap keeps its original owner. Later ambiguous inputs stay
separate and cannot prove use of either owner. Retries and parallel consumers
remain separate attempts. Read one journal per invocation, up to 64 MiB
by default (`--max-bytes`). See the [usage evidence notes](BUILD_TRACE.md#p17-which-dependency-supplied-this-input).

### Reviewing large trace journals

Pass the same `--max-bytes N` to each command that reads a large journal.
For example, to allow a 72 MiB recording and review its unobserved inputs
offline, run

```sh
bst-usage run.jsonl --snapshot graph.json --only-unobserved --max-bytes 75497472
bst-impact --snapshot graph.json --suggest-build app.bst --trace run.jsonl --max-bytes 75497472
bst-optimize --snapshot graph.json --suggest-build app.bst --trace run.jsonl --max-bytes 75497472
bst-lint --snapshot graph.json --trace run.jsonl --max-bytes 75497472
```

| Limit | Default | Applies to |
| --- | ---: | --- |
| Record | 64 KiB | One JSON Lines record including its newline. Fixed for all commands. |
| `--max-bytes` | 64 MiB | Each journal, including stdin. |
| `--max-total-bytes` | 256 MiB | All `--trace` inputs to impact, optimization or lint. Lint gives `--baseline-trace` its own allowance of the same size. |

Both byte options take positive integers. For four journals of up to
72 MiB each on one side, use `--max-bytes 75497472 --max-total-bytes 301989888`.
For one journal larger than 256 MiB, raise both limits on the commands
with `--trace`. The `bst-usage` hint for `bst-impact` includes the necessary
limits. Raising the replay limit cannot recover events lost at capture.

Checks include filtered events and the footer. An overrun, invalid journal
or duplicate run ID on one side stops the review with exit 2 before any
suggestions or findings are printed. These options leave the
[release evidence limits](docs/releases.md#shared-input-journals) unchanged.

### When trace evidence is comparable

`bst-usage`, `bst-impact`, `bst-optimize` and `bst-lint` check the same
[recorded context](BUILD_TRACE.md#run-context-v1) before treating a
missing witness as a reason to review removal. With a strict snapshot,
the BuildStream version, project name, explicit option map and Python
plugin inventory must be known and match. Existing checks on consumer
and provider keys, action coverage and the build outcome still apply.

| `compatibility.status` | Effect |
| --- | --- |
| `matching` | The attempt can contribute candidates if coverage permits. |
| `unknown` | Missing evidence such as `missing-plugins` withholds suggestions. Lint lists skipped comparisons. |
| `conflicting` | A reason such as `bst-version-mismatch` withholds suggestions. Lint rejects conflicting inputs with exit 2. |

Historical journals still replay. Positive observations remain visible
when context is missing or different. With a snapshot, affected unwitnessed
providers become `unknown` and disappear from `--only-unobserved`. Without
a snapshot, `bst-usage` can still list staged files without witnesses.
It cannot identify a declared role for removal.

To investigate `missing-plugins`, check `bst-doctor`. An external `bst`
may use an environment the snapshot command cannot inspect. For a fresh
pair on Linux, select the recorder's own environment and pass the same
project options to both commands. Ensure that environment has the required
plugins. Recording runs an actual build. Choose a job with uncached work.

```sh
BST_TOOLS_BST=private bst-snapshot --option arch x86_64 app.bst -o graph.json
bst-trace --syscalls --option arch x86_64 -o fresh.jsonl app.bst
bst-usage fresh.jsonl --snapshot graph.json --only-unobserved
```

### Simulating unobserved build roles

Use the original `bst-trace` journal with the strict snapshot used for
`bst-usage`. Both commands replay the complete journal so a display filter
cannot hide a witness. They require no live project or BuildStream installation.

```sh
bst-impact --snapshot graph.json --suggest-build app.bst --trace run.jsonl
bst-optimize --snapshot graph.json --suggest-build app.bst --trace run.jsonl \
    --all --build-history timings.json --jobs 4
```

Only **direct build roles** marked `unobserved` in every selected attempt
enter the simulation. Repeat `--trace` for additional runs of the same
consumer and configuration. A positive observation, runtime contribution
or unknown status in any attempt excludes the corresponding role. For
example, adding a cache-only run leaves no candidates. Each journal must
have a distinct run ID, a matching attempt and matching strict keys. Use
separate snapshots and reviews for different architectures. One input can be `-` for stdin.
See [reviewing large trace journals](#reviewing-large-trace-journals) for byte limits.

- `bst-impact` simulates all eligible changes together. `--target` selects
  roots and `--scope` limits root views. The local `usage.build_inputs`
  still explains what the consumer loses and shows surviving paths, even
  when it is nested inside an image. With `--build-history` the estimate
  counts only jobs leaving the full graph across **all** selected roots.
- `bst-optimize` ranks eligible edits, then simulates the first ten by
  default. Use `--all` to match the impact batch. It compares each edit
  alone and the whole batch. Shared work can disappear only after the
  last path is removed. Missing timings leave totals unknown.
- Both JSON reports include `usage.attempts` with per-provider statuses
  and `compatibility` for each run, `usage.eligible` before any limit and `usage.edits` with roles before
  and after each selected edit. A `build+run` edge always keeps `run`.
  With no candidates, impact shows an unchanged graph and optimization
  omits `scenario`.

Trace review is advisory. Successful analysis exits 0. Incompatible
inputs, explicit removals and `--check` in this mode exit 2. Verify a
proposed change in a disposable build before editing the project.

## Following libraries into an image

For release CI, [publish a portable manifest](docs/releases.md) with
`bst-sbom --export-release producer.json published --artifact base image.tar`.
Check it offline using `bst-sbom --validate-release published`. The catalog
preserves each producer and output even when archive bytes match.
Use `bst-sbom --containment published --containers-of base` to
[trace intact archive paths](docs/containment.md) through enclosing images.
For several repositories, [freeze a release scope](docs/release-scope.md)
with `bst-sbom --make-scope` and use `--release-scope` to find downstream
builds, verified imports or shipped copies by revision, output or path.
For unpacked files and linked libraries, add [`--assembly plan.json`](docs/assembly.md)
to follow renames, overlays, archive members and strip or objcopy steps.
Use [`--compare-releases`](docs/release-review.md) to review both sets of
paths and gate new inclusions, forbidden providers or incomplete evidence.
The review also shows [declared compiler and snapshot changes](docs/release-review.md#declared-build-metadata)
along those paths, even when the shipped files are byte-identical.
Supply [required destinations](docs/release-review.md#required-destinations)
with `--before-expectations` and `--after-expectations` to catch a file
left unexplained by both assembly plans.

`bst-sbom` builds an offline evidence report for **one final image**. Supply
a tar checkout with the bytes you intend to ship. The command scans the
archive without extracting or running any of its members. Only the image
determines inventory membership. Toolchain files, link inputs and uninstalled
archives stay out of `files` unless present there.

```sh
bst artifact checkout --deps none --no-integrate --tar image.tar image.bst
bst-sbom --image image.tar

# Analyze ELF from the same inventory (install bst-tools[elf]).
bst-sbom --image image.tar --analyze-elf --file /usr/bin/player
bst-sbom --image image.tar --analyze-elf --elf-root /usr/bin/player --profile loader.json

# Alternatively, replay a saved ELF report.
bst-elf --archive image.bst image.tar --json > elf.json
bst-sbom --image image.tar --elf elf.json --file /usr/bin/player
```

`--analyze-elf` runs the [ELF analyzer](docs/elf.md) in process and shares
the scanned inventory. Use `--elf-owner` to override the default label
`image.bst`. The analyzer audits all ELF roots unless restricted by repeatable
`--elf-root` (alias `--path`). Use `--file` to select a result without limiting
the audit. The options `--profile`, `--library-path`,
`--max-elf-size` and `--max-contexts` use the same semantics as bst-elf.

With no ELF input, `coverage.elf` is null and `coverage.unaudited` lists
the ELF roots without an audit. With either direct or saved evidence,
review `coverage.elf.errors`, `coverage.unaudited` and `coverage.unresolved`
separately. A missing provider is an audit result. An omitted root or
unreadable ELF limits coverage. Baseline checks reject incomplete audits.

To follow a static archive, save the original link output and its map
(`-Wl,-Map=media.map`), the exact archive used, and the post-strip file.
For example, the following query lists shipped files reachable from the
archive digest. Replace `--provider "$sha"` with `--file /usr/bin/player`
to explain a file in the other direction.

```sh
sha=$(sha256sum libcodec.a | cut -d' ' -f1)
bst-sbom --image image.tar --elf elf.json \
    --link linked/libmedia.so media.map \
    --archive /usr/lib/libcodec.a libcodec.a \
    --transform strip linked/libmedia.so stripped/libmedia.so \
    --provider "$sha" --format json
```

- Repeat `--link OUTPUT MAP` for different link outputs. The parser reads
  nonempty input section rows in ELF LLD and GNU ld maps. A load list, a
  zero-size section or a discarded input section alone supplies no edge.
  A mapped section can be metadata. It does not prove executable code
  survived optimization or stripping.
- `--archive MAP_PATH FILE` binds the exact spelling from the map to a
  regular ar archive. Its SHA-256 and member table are read together. A
  missing binding or duplicate member name cannot supply a provider path.
  An absent named member in a supplied archive is an input error.
- `--transform strip BEFORE AFTER` and `--transform objcopy BEFORE AFTER`
  connect file digests across transformations. Equal contents already
  match by digest. Map/output pairs, archive bindings and transformations
  are caller assertions. Retain the original build evidence for review.
- With a single link, add `--trace media.jsonl --consumer media.bst` to
  show which staged provider supplied each recorded archive open. The
  journal records path observations. Byte identity and linkage require
  separate evidence.
- Use `--elf -` to read JSON on stdin. The report must come from a single
  image owner. Paths and file digests are checked against the archive.
  Resolution follows the recorded loader profile in each root's own
  context. The command never infers a requirement from a basename or
  command-line option. Plugins remain visible without assuming `dlopen`.

The native JSON report retains the inventory and evidence tables. `inventory_sha256`
identifies the sorted non-directory entries, including contents, link
targets, modes and ownership. It excludes tar order, timestamps and
optional provenance annotations. `selection.matches`
lists one witness per matching shipped path for `--provider`. For `--file`
it lists incoming evidence for that path. Edge references identify image
paths or zero-based entries in `members`, `transforms` and `requirements`.
Symlinks are inventory entries. Query the actual regular ELF path to inspect
its dependencies. `coverage` shows unaudited ELF roots, unresolved
requirements and unbound or ambiguous members. A partial report can have
zero matches. Review coverage before using negative results.

Each map and ELF report is limited to 64 MiB. The inventory is held in
memory. Use trusted archive sizes. See the [link evidence design](BUILD_TRACE.md#p18-where-did-the-library-go)
and the [Linux fixture](benchmarks/sbom_live.py).

### Searching multiple images

Try the [offline three-image exercise](docs/sbom.md#three-image-exercise)
to distinguish an embedded tar, a loose copy and a repacked image.

Use `--report NAME JSON` to search saved native inventories without reopening
tar files, maps or build inputs. Give each image a unique label. Supply one
query per invocation. Both old and new v1 reports are accepted.
For repeated searches add [`--index sbom.db`](docs/sbom-index.md) to reuse
verified reports. Add `--index-stats` for separate counters on stderr.

```sh
# Which shipped files can we trace back to this archive?
bst-sbom --report desktop desktop.json --report recovery recovery.json \
    --provider "$(sha256sum libcodec.a | cut -d' ' -f1)"

# Which roots require this SONAME, and where does resolution fail?
bst-sbom --report desktop desktop.json --report recovery recovery.json \
    --needed libmedia.so --format json

# Inspect the same path directly from two archives.
bst-sbom --image desktop.tar --elf desktop.elf.json \
    --image recovery.tar --elf recovery.elf.json --file /usr/bin/player
```

With repeated `--image`, use `--analyze-elf` for all images, give one
`--elf` per archive in order, or omit ELF analysis. Use separate single-image invocations to bind maps, scripts,
transforms, archives and traces before searching saved reports. No evidence
passes between images, even if they contain identical files. Saved reports
are trusted inputs limited to 64 MiB each. A previous selection is ignored.

The `sbom-search` JSON result preserves each image's name, inventory digest,
loader profile, coverage, `matches` and `possible`. Images with no hits stay
visible. Path and digest searches include evidence on the returned edges.
`--needed` matches the exact requirement string, including interpreter paths
and unresolved names. Each result retains its ELF root, consumer,
resolution status and candidates. Resolved rows add `provider_sha256`.

### LTO, linker scripts and ambiguous transformations

Save a map and the symbol resolutions from the **same link**. Use
`-Wl,--save-temps` with ELF LLD for Full LTO or ThinLTO. GCC with GNU ld
can emit a `.res` file with `-flto -save-temps`. For C++, pass
`-Wl,--no-demangle` so map symbols match the raw names in the resolution
file. Bind the exact output path
used for `--link` in each `--lto` and `--script` option.

```sh
bst-sbom --image desktop.tar --elf desktop.elf.json \
    --link libmedia.so media.map \
    --archive libcodec.a libcodec.a \
    --lto libmedia.so libmedia.so.resolution.txt \
    --script libmedia.so libgroup.so \
    --transform strip libmedia.so stripped/libmedia.so \
    --format json > desktop.json
```

- **LTO.** A prevailing definition must match one emitted symbol in a
  nonempty LTO input section in the map. Archive bindings use exact paths
  and check member offsets where supplied. GCC can spell an archive as
  `./libcodec.a`. Use that spelling for `--archive`. Inspect `lto` for
  missing resolutions, unbound inputs, linker redefinitions, ambiguous
  symbols and definitions without a surviving symbol. Inlined, renamed,
  folded or eliminated definitions can leave no identifiable symbol.
  An emitted symbol establishes a link-time contribution. Subsequent
  transformations may change the code.
- **Library scripts.** Repeat `--script` for GNU-style `INPUT`, `GROUP`
  and nested `AS_NEEDED` lists. The parser accepts comments, quoted paths
  and common format directives. It correlates archive names with observed
  members and exact image paths with resolved ELF requirements of that
  output. `INCLUDE`, `SEARCH_DIR`, sysroot and `-l` references remain
  unresolved. No script is executed and no referenced host path is opened.
  Layout blocks such as `SECTIONS`, `MEMORY`, `PHDRS` and `VERSION` are
  recorded as unresolved and skipped without evaluating their contents.
- **Ambiguous transformations.** Repeat `--transform` when several original
  binaries can produce the same stripped or objcopied bytes. Identical
  declarations collapse. Competing edges have status `ambiguous`. Only
  `selection.possible` traverses them. Confirmed `selection.matches`
  still follows independent evidence. Cycles are errors.

Review `coverage.lto_gaps`, `coverage.script_gaps` and
`coverage.ambiguous_outputs` before interpreting a negative result.
These counters are advisory. The baseline check below covers ELF
resolution. Each map, script and resolution file is limited to 64 MiB.
See the [optimized link fixture](benchmarks/sbom_lto.py).

### Exporting SPDX and checking image regressions

Keep a reviewed native report from the reference image. Use the same
loader profile for both audits and leave `bst-elf --path` unset to cover
every regular ELF root.

```sh
# Once, on the reference revision
bst-elf --archive image.bst reference.tar --json > reference.elf.json
bst-sbom --image reference.tar --elf reference.elf.json --format json > baseline.json

# In CI, on the candidate revision
bst-elf --archive image.bst image.tar --json > elf.json
bst-sbom --image image.tar --elf elf.json --format spdx-json --native-output image.native.json > image.spdx.json
bst-sbom --image image.tar --elf elf.json --baseline baseline.json --check --format json > comparison.json
```

Omit `--format json` on the last line for a text summary. The JSON
`comparison` lists added, removed and modified paths. Its `requirements`
distinguishes newly unresolved providers, persistent findings, repairs,
removed requirements and resolved providers whose path or digest changed.
The key includes the ELF root, consumer path, inherited RPATH, requirement
kind and name. Rebuilding the consumer alone does not reset a finding.

| Exit with `--baseline FILE --check` | Meaning |
| --- | --- |
| 0 | No newly unresolved requirement |
| 1 | At least one new unresolved requirement, including a formerly resolved one |
| 2 | Invalid input, incomplete ELF audit or a different loader profile |

Without `--check`, a valid comparison exits 0. For incomparable audits
the file diff remains available, `comparison.gaps` lists the reasons and
`comparison.requirements` is null. A baseline is a trusted `bst-sbom` v1
JSON report up to 64 MiB. Keep it separate from the candidate output.
SPDX lacks the loader contexts used for the check.

The SPDX 2.3 export describes the image as one package. It includes
regular files and hardlinks with SHA-1 and SHA-256, path-based IDs,
a package verification code for nonempty file sets and `DEPENDS_ON`
relationships from audited ELF roots to resolved providers. Comments
reference rows in the matching native report. The document comment binds
its exact SHA-256 and length. Use `--native-output FILE` to save those bytes
during the same export. Choose a new path on each run. Keep that report for
symlinks, special files, static archive evidence and unresolved candidates.
Supplier and license fields use `NOASSERTION`. No version is inferred.
Set `SOURCE_DATE_EPOCH` to reproduce the creation timestamp and namespace.
Install the matching `bst-tools-core` from this checkout for the extra
checksum. The Linux probe validates the export using
`pyspdxtools -i image.spdx.json` from the optional `spdx-tools` package.

## Planning local builds

Use `bst-plan` to estimate work for the current project or for a saved
cache state. It reads `bst --strict show` and never runs a build, removes
artifacts or requests an artifact pull. Use `bst-rebuild-select` to answer
the separate structural question of which elements connect a target to a
changed dependency.

```sh
bst-plan image.bst sdk.bst -C /project -o arch aarch64
bst-snapshot image.bst sdk.bst -C /project --option arch aarch64 --cache-state -o local.json

# Compare the observed cache with a hypothetical empty artifact cache.
bst-plan --snapshot local.json --build-history timings.json -j 4
bst-plan --snapshot local.json --build-history timings.json -j 4 --cold

# Check just the SDK with the saved observations.
bst-plan sdk.bst --snapshot local.json --check --format json
```

With a snapshot, positional names select exact roots within that graph.
Omit the names to plan all saved targets. Use `--snapshot -` to read stdin.
`bst-snapshot --cache-state` records a top-level `cache_state` map alongside
the keys in the same graph query. It works with basic, detailed and
provenance snapshots. These observations can go stale. They are excluded
from structural diffs and discarded by simulated removals. A snapshot
without states requires explicit `--cold`, which assumes all buildable
artifacts are absent. This simulation cannot discover unresolved sources
that were never recorded.

`--deps` selects the initial requirements as in `bst build`. The default
here is always `run`, independent of user configuration.

| Selection | Initial requirements |
| --- | --- |
| `run` | Targets and their runtime closures |
| `none` | Just the target artifacts |
| `build` | Direct build dependencies of each target and their runtime closures |
| `all` | Entire reachable graph, including tools behind cached artifacts |

Every selected cache miss also requires its direct build dependencies and
their runtime closures, recursively. Cached artifacts skip their own build
requirements. A cached compiler may still need a missing runtime library
before another job can use it. Shared work is counted once across targets.

The report lists `build`, `cached`, `blocked` and `unknown` elements.
Each entry in `elements` gives the original state and one reason for inclusion
(`via` and `required_by`). The local model counts `buildable`, `fetch needed`
and `waiting` with a known key as candidates. A failed artifact blocks the
plan unless `--retry-failed` or `--cold` is set. Junctions and unresolved
references block the plan. Unrecognized states and `waiting` without a key
remain unknown. Blocked and unknown jobs make `complete` false and can
hide additional build requirements. With `--check`, exit 1 means pending
builds or an incomplete plan, 0 means no local work, and 2 means invalid
input or a command error.

Pass [build history](#estimating-rebuild-time) to estimate the candidate
jobs. The serial sum, critical path and optional `--jobs N` schedule are
reported only for complete plans with full timing coverage. Runtime
dependencies can build in parallel with their owner. Staging waits for
both. `--jobs` limits concurrent element builds, independently of compiler
threads per element. The simulation dispatches ready jobs by name and
uses their historical medians. Actual elapsed time depends on BuildStream
scheduling, resource contention, source downloads and remote artifact hits.

### Checking a prediction against a build log

Save the prediction **before** the build. Use a fresh main log for one
invocation with the same project options, roots and dependency selection.

```sh
bst-snapshot image.bst --details --cache-state -o candidate.json
bst-plan --snapshot candidate.json --format json > plan.json
bst --strict --log-file run.log build --deps run image.bst
bst-plan --from-plan plan.json --actual run.log --check
```

Alternatively, recompute from the pre-build snapshot. This also works for a
cold simulation, and lets you add history and parallel estimates.

```sh
bst-plan --snapshot candidate.json --actual run.log --format json > audit.json
bst-review baseline.json candidate.json --actual run.log
```

`--actual` accepts a single BuildStream main log in the default format or
with `%{elapsed-us}`. Use `-` for log stdin in headless mode. The comparison
requires `--from-plan` or `--snapshot` so cache changes caused by the run
cannot silently replace the prediction. Saved plans retain their own options.
Plans created before key capture can still be compared by exact element name.
Replay normalizes omitted keys to JSON `null`. Invalid required fields,
inconsistent action groups and malformed estimates exit 2 before comparison.
Optional extension fields survive replay.

The JSON output keeps the prediction and adds `actual`. Its `elements` map
includes per-element outcomes, logged key prefixes, counts and elapsed
seconds for successful builds and pulls. The session elapsed time includes
other work and may differ from the sum of job times.

Use `actual.consistent` for CI. Each row's `successes` lists every successful
pull and build in log order, with its own `logged_key` and `evidence`. The
displayed `observed_key` can match even when an earlier pull conflicts.
Inspect `issues` for `multiple`, `missing`, `ambiguous` and `mismatch`.
Failed attempts and skipped pulls can precede a valid retry.

| Group | Meaning |
| --- | --- |
| `matched` | The local build action matched and no key contradicted the plan. Check the row’s `issues` for missing evidence or multiple successes. |
| `unexpected` | A successful build was absent from the predicted build list, including apparent cache hits. |
| `pulled` | An artifact was successfully pulled instead of built. A failed or skipped pull supplies no evidence of a hit. |
| `skipped` | An explicit build skip, or a predicted job with no build or successful pull in a complete successful log. Absence alone does not establish a cache hit. |
| `failed` | A build failed without a subsequent successful build. |
| `unobserved` | A predicted job lacks a conclusive result. Interrupted or partial logs cannot establish implicit skips. |
| `key_mismatch` | A logged key prefix conflicts with a recorded key. Also flags unexpected jobs or pulls with conflicting keys. Prefix agreement cannot prove artifact identity. |

With `--actual --check`, exit 0 requires a complete plan and successful
session, one successful build per prediction and no discrepancies. Exit 1
signals differences (including substitutions by pulls), duplicate builds or
incomplete evidence. Invalid input, unrecognized logs and multiple sessions
exit 2. Without `--actual`, the existing check for pending work is unchanged.

### Analyzing build time across runs

Use `bst-plan --run SNAPSHOT LOG` for each build, oldest first. Capture the
strict graph and local cache state **before** each invocation. Keep the same
project options, BuildStream version, targets and `--deps` selection as the
build. Supply a separate main log for each run. A single log can come from
stdin using `-`. Analysis is offline and leaves inputs untouched.

```sh
bst-snapshot image.bst --cache-state -o before-1.json
bst --strict --builders 4 --log-file run-1.log build --deps run image.bst
# After the change, capture again in the cache used for the second build
bst-snapshot image.bst --cache-state -o before-2.json
bst --strict --builders 4 --log-file run-2.log build --deps run image.bst

bst-plan --run before-1.json run-1.log --run before-2.json run-2.log --jobs 4
bst-plan --run before-2.json run-2.log --build-history earlier.json --format json
```

Use `--cold` only when the build started with an empty cache. It also
allows snapshots without cache observations. Use separate empty caches
for comparable cold reruns. Use `--retry-failed` if the build retried failed
artifacts. The original `--actual` mode remains available for checking job
selection against a saved prediction.

#### Reading the timing report

- `predicted` uses the local pre-build plan and per-element median build
  times. Seed `--build-history` with earlier jobs only. Each complete run
  contributes successful local builds **after** its own prediction. The
  prediction is null until every required build has a measurement.
  A known plugin inventory change resets the sample pool, even across a
  gap in metadata. That run keeps its observed times but has no prediction
  or rerun savings. Later runs use samples from the new inventory.
- `observed` reconstructs the longest dependency path from logged job
  durations. A successful pull satisfies the artifact and prunes its
  build-only inputs. Consumers still wait for runtime staging. The model
  allows independent jobs to run in parallel. It excludes queue time,
  failed attempts, fetches and scheduler overhead. Session elapsed time
  includes those costs. `prediction_error_seconds` is observed minus
  predicted critical path time. Positive values mean an underestimate.
- `observed.ranking` shows how much the critical path could shrink if one
  job took zero time and all other costs and dependencies stayed fixed.
  For parallel branches of 10 and 9 seconds, the 10-second job can save
  at most 1 second. Equal branches can leave no individual savings.
  These estimates cannot be added together.
- `rerun` compares consecutive complete sessions with the same targets,
  task dependencies and build/pull choices. It reports the change in
  session time, critical path and each previously ranked job. Positive
  savings mean faster execution. `isolated_path_seconds_saved` applies only
  that job's new duration to the previous model. Other changes can also
  affect the rerun. Changed workload or missing evidence leaves `rerun` null.

#### Measuring waits and builder capacity

Default logs give truncated whole-second durations. To capture short jobs
and concurrency, merge the `logging` settings from [timing.conf](examples/timing.conf)
into the BuildStream config used for both runs. The following format
adds wall-clock timestamps to the usual elapsed time and job identity.

```yaml
logging:
  key-length: 64
  message-format: '[%{wallclock-us}][%{elapsed-us}][%{key}][%{element}] %{action} %{message}'
```

`timeline` partitions wall time into build only, successful pull only,
their overlap, and unknown intervals with neither activity observed.
`pull_job_seconds` sums successful pull durations, so concurrent pulls
can exceed their wall-time coverage. Missing or contradictory timestamps
leave the timeline null with a reason. The time-of-day format supports
crossing midnight for sessions shorter than 24 hours.

For each job, `dependency_ready_seconds` is the session offset at which
its last observed prerequisite completed. `ready_wait_seconds` runs from
that point to its start. Supply `--jobs N` equal to the actual `bst --builders N`
limit to measure how much of a build's wait coincided with all builder
slots occupied. The remainder is unexplained. Without this limit the
entire wait is unclassified. Overlapping waits must not be summed.
`unused_slot_seconds` counts available builder slots over time. Fetches,
scheduler decisions or resource constraints may prevent using them.
These measurements alone cannot establish why a job waited.

The text view shows up to ten waits, recommendations and rerun checks
per run. JSON `query: "build-timing"` includes all rows. `--check` exits
1 for incomplete job evidence, including a failed session, missing or
multiple successes, unexpected jobs and missing or conflicting key evidence.
A short prefix that matches multiple full keys for the same element
anywhere in the series is ambiguous, even if a later run reveals the
collision. Inspect `runs[].jobs` for each successful event. Incomplete
runs contribute no timings to later forecasts. Lack of prior history or wall-clock timestamps
alone does not fail a complete job comparison. Invalid inputs exit 2.

### Auditing cache efficiency

Use `bst-cache-audit` to investigate repeated work across CI runs. Capture
each strict graph **before** building and use a separate main log for each
invocation. Keep the same project, BuildStream version, options and dependency
selection. The targets can vary. The report flags plugin inventory changes
under `compatibility`. It counts observed builds, repeated keys and elapsed
work independently. A change to an unrelated plugin can change the inventory
without affecting any artifact. For example, collect one pair per revision.

```sh
mkdir -p runs
run="runs/$(date -u +%Y-%m-%dT%H%M%SZ)"
bst-snapshot image.bst --cache-state --details -o "$run.json"
bst --strict --log-file "$run.log" build --deps run image.bst
```

Pass pairs oldest first. These examples use two saved runs.

```sh
bst-cache-audit --run runs/2026-12-01.json runs/2026-12-01.log \
                --run runs/2026-12-02.json runs/2026-12-02.log \
                --explain llvm.bst
```

In Bash, collect all pairs in filename order for a weekly CI report.

```bash
pairs=()
for snapshot in runs/*.json; do
    pairs+=(--run "$snapshot" "${snapshot%.json}.log")
done
bst-cache-audit "${pairs[@]}" --days 7 --format json --check > cache-report.json
```

Open the same pairs with `bst-review "${pairs[@]}" --days 7` for
[interactive cache history](#reviewing-cache-history).

To relate package growth to work on other packages, bind each run to
a pair of [saved CAS observations](docs/cas.md#relate-growth-to-later-build-time).
Use `bst-cache-audit --pressure runs/pressure.json --json` or open the
same manifest with `bst-review --pressure runs/pressure.json`. Two packages
can gain the same file while another package loses a key. The
[ranking](docs/cas.md#read-the-evidence) shows both packages. Global
totals count the file once per interval and a later verified rebuild
once per job. Check worker and quota logs to investigate eviction.

The optional `--days` window follows [the series date rules](#recurring-rebuild-costs).
Only runs in the window count, including the first one. Use `--deps` to match
the build invocation. One main log can come from stdin as `-`.

The report separates three kinds of evidence.

- **Local availability** is the number of cached artifacts divided by cached
  plus buildable or pending artifacts in the pre-build plans. Each required
  element counts once per run across all roots. Blocked and unknown entries
  are separate. Snapshots without cache states contribute only log and key
  evidence. A missing job does not establish a cache hit.
- **Scheduler activity** counts successful builds and pulls separately.
  The report distinguishes changes of the strict key, a previously cached
  key now pending, a build despite a cached state, and skipped or failed
  pull attempts before a build. These observations can overlap. A changed
  worker, cleanup or an unavailable remote can have similar effects.
  `--explain ELEMENT` shows the timeline, local edits and changes to staged
  build inputs, including runtime dependencies. These are candidate causes.
- **Repeated work** counts successful builds after the first successful
  build of the same element and full key, including a return to a previous
  key. A pull or failed attempt cannot establish a previous build. Times
  sum the logged durations of repeat jobs. They include parallel work
  and do not predict wall-clock savings or prove a build was avoidable.

For full-key evidence, set `logging.key-length` to `64` in the BuildStream
user configuration for the build. With the default abbreviated keys,
the tool checks the prefix against the paired snapshot and all known keys
for that element in the selected runs. A repeat is classified as `full`
only when both builds logged matching full keys. The `prefix` subtotal
uses snapshot-supported matches. Missing, mismatched and ambiguous keys
remain in activity totals but cannot establish repetitions.

`--top N` limits the ranking (default 10). `--all` includes every repeated
key. JSON retains every run and successful job, including the key evidence,
duration and previous build run number where applicable. `--check` exits 1
for repeats of either kind, builds despite a cached state, unverifiable
successful jobs, multiple successes for one element within a run,
incomplete sessions or plans, failed builds or unobserved predictions.
Successful pulls and implicit skips alone do not fail this
check. Invalid input, reused log files and incompatible snapshots exit 2.

### Estimating rebuild time

Collect timings from the main logs of comparable builds. Give each build
a fresh log file and keep separate histories per project, architecture,
build configuration and worker class. Matching uses the exact element name,
including junction prefixes, so a change of cache key can use previous timings.

```sh
bst --log-file run-1.log build image.bst
bst-build-history run-1.log -o timings.json

# After another build, merge only new logs. Each occurrence counts as a sample.
bst-build-history --merge timings.json run-2.log -o timings.json
bst-rebuild-select image.bst vfs.bst --snapshot graph.json --build-history timings.json
bst-impact before.json after.json --build-history timings.json --format json
```

For CI, bind the timings to the strict snapshot of the build that produced
the log. Keep each snapshot paired with its own log when merging.

```sh
bst-snapshot image.bst --option arch aarch64 --cache-state -o before.json
bst --option arch aarch64 --log-file arm.log build image.bst
bst-build-history --snapshot before.json arm.log -o arm.json
bst-plan --snapshot before.json --build-history arm.json
```

This writes history v2. Each successful build or pull must match an element
in the snapshot by full name and have a matching full key or logged prefix.
A conflicting pull rejects the input even if a later build matches. A
prefix alone cannot establish artifact identity. The history records the
project, explicit options, BuildStream version and strictness once. Scoped
measurements require all four fields to match. Keys can change across builds.
When present, the snapshot's `plugins_sha256` also travels with the history.

Check `estimate.compatibility.status` before using a forecast.

| Status | How to read the estimate |
| --- | --- |
| `matching` | All recorded context fields agree. Coverage and worker speed still matter. |
| `unknown` | Legacy history or an external engine lacks evidence. The forecast remains available with a warning. |
| `conflicting` | A known inventory changed. Historical medians and the measured subtotal remain visible. Serial, critical path and worker forecasts are withheld. |

Without `--snapshot`, collection selects v1 and pools timings by element
name only. Merges reject mixed versions, different plugin inventories and
a fingerprint on only one side. Recollect logs against the original snapshots
to scope them. If a snapshot lacks plugin metadata, keep its history separate
from fingerprinted samples. No plugin information is inferred from the
current environment.

`bst-build-history` accepts multiple logs or `-` for stdin. It reads successful
scheduler build jobs in the BuildStream 2.8 default message format, including
the job log filename. It also accepts `%{elapsed-us}` in place of `%{elapsed}`.
Each successful local build supplies one measurement. Pulls, failures,
skips and nested plugin activities contribute no samples.
As with `--run`, supplying the same log twice in one invocation exits 2.
This covers hard links, symlinks and repeated stdin. Separate files with
identical content count independently. Saved histories carry no log file
identities, so pass only new logs to `--merge`.
A log with no recognized jobs produces a warning and contributes zero samples.
Check the format when a build with fresh artifacts gives this warning.
File output is replaced atomically. Use a single writer for a shared history.

CI can also supply successful timings directly in this versioned JSON format.
Durations are nonnegative finite seconds. Optional `resolution_seconds`
records truncation precision and defaults to zero.

```json
{"format_version": 1, "measurements": [
  {"element": "vfs.bst", "seconds": 12.5},
  {"element": "image.bst", "seconds": 0, "resolution_seconds": 1}
]}
```

The selection command keeps stdout suitable for scripts and writes the
estimate to stderr. With `--format json`, both commands add an `estimate`
object. With no timing file the output is unchanged.

- `selected` counts unique candidates. For `bst-impact` this includes only
  observed key changes across the compared targets and scope. Added, removed
  and unknown-key elements are excluded. Simulations have no new keys.
- `covered`, `missing`, `single_sample` and per-element sample counts show
  how much evidence supports the estimate. A recorded zero is valid.
  A whole-second log entry of zero represents less than one second.
- `known_seconds` sums per-element medians for the covered subset. The range
  sums observed minima and maxima, adding the logging resolution to each
  upper endpoint. It describes the samples and gives no statistical guarantee.
- `serial_seconds` sums medians for the full selection. For rebuild selection,
  `critical_path_seconds` sums medians on the longest dependency path assuming
  unlimited parallel workers. Both are null when any candidate lacks data.
  With no coverage the known subtotal is also null. An empty selection costs zero.

These estimates describe work within the selected graph. Actual elapsed time
also depends on cache hits, scheduling, available workers and other jobs.

### Project option shorthand

Live query executables accept repeatable `-o NAME VALUE` / `--option NAME VALUE`.
`bst-snapshot` and `bst-trace` use `-o FILE` for output and `--option NAME VALUE` for project options.

```sh
bst-rebuild-select image.bst vfs.bst -o arch aarch64 -C /project
bst-snapshot image.bst --option arch aarch64 -o graph.json
```

Project options apply only when a command loads a live project.

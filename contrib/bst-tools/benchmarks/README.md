# Graph benchmarks

Run from the repository root with the [development install](../README.md#development).
Each invocation uses a fresh process. For example, on Linux or macOS run

```sh
for size in 1000 10000 50000; do
    python3 contrib/bst-tools/benchmarks/graphs.py --size "$size" --views closure combined browser
done
```

To measure a project, pass two exported snapshots with at least two common
targets for the switch test. Choose a search term that occurs in the changes.

```sh
python3 contrib/bst-tools/benchmarks/graphs.py --snapshots before.json after.json \
    --search llvm --width 80 --height 24 --views closure combined browser
```

The script returns one JSON object. With an empty `--views` it skips Textual.
It reads the snapshots locally and does not invoke BuildStream. Generated
files live in a temporary directory. Avoid comparing runs at different
terminal sizes or with different graph shapes.

## Workload and method

Generated v1 snapshots contain two targets over two four-way trees with shared
runtime dependencies. One branch changes from runtime to build for one target
and vice versa for the other. The 50k pair has 74,994 edges per graph, two
changed declarations and 49,998 changed role rows per target. Names include a
long junction prefix. There are no plugin details, workspaces or provenance.
Graphs with many changed edges, very deep chains or different plugin inputs
may have substantially different costs.

Measured on Linux x86-64, Xeon Platinum 8573C, CPython 3.12.16 and Textual
8.2.8 at 80×24. Current results are medians of three independent processes
per size. The baseline is one run at commit `38238cf` with the same generator,
with the browser measured in a separate process. Use these as local reference
points. Scheduling and Textual idle waits affect the timings.

## Results

All times are in milliseconds. Peak RSS covers the process including fixture
generation, snapshot reads, both graphs, the comparison and UI measurements.
Tree time covers query and text rendering in memory. It excludes terminal I/O.
The CLI now streams lines, while this benchmark deliberately retains the same
in-memory renderer on both revisions.

| Elements | Read pair | Render tree | Build comparison index | Summary | Peak RSS (MiB) |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 1,000 | 10.5 | 3.1 | 6.6 | 1.7 | 44.9 |
| 10,000 | 137.7 | 49.0 | 104.6 | 35.2 | 89.3 |
| 50,000 | 1,256.9 | 360.2 | 1,372.2 | 248.4 | 380.4 |
| 50,000 baseline | 1,482.3 | 399.2 | 3,362.6 | 259.0 | 907.6 |

UI times start with an already loaded model. The two comparison views run
sequentially on the same model, so the combined screen can reuse path caches.
The combined test mounts only the reachability screen. The timer includes
Textual's test pilot waiting for the UI to settle. Filtering sets the complete
query `component-00000` once, yielding ten rows. Clearing it restores the full
result. Switching selects the second target with the filter cleared.

| View | Elements | Open | Filter | Clear | Switch target |
| --- | ---: | ---: | ---: | ---: | ---: |
| bst-closure-diff | 1,000 | 301.3 | 47.8 | 52.6 | 54.4 |
| bst-closure-diff | 10,000 | 407.6 | 72.3 | 83.1 | 123.9 |
| bst-closure-diff | 50,000 | 789.4 | 55.9 | 84.9 | 435.6 |
| bst-closure-diff baseline | 50,000 | 16,381.6 | 182.9 | 4,336.4 | 3,911.7 |
| Combined inspector | 1,000 | 272.8 | 50.5 | 83.4 | 63.3 |
| Combined inspector | 10,000 | 287.6 | 145.2 | 82.0 | 112.4 |
| Combined inspector | 50,000 | 451.9 | 101.3 | 85.8 | 270.9 |
| Combined inspector baseline | 50,000 | 11,752.4 | 705.6 | 5,054.4 | 4,442.9 |

The browser starts from the first graph. Search includes submission,
path discovery and revealing the first result in a collapsed tree.

| Elements | Open browser | Search | Next result |
| ---: | ---: | ---: | ---: |
| 1,000 | 169.6 | 136.8 | 49.5 |
| 10,000 | 211.3 | 182.0 | 39.4 |
| 50,000 | 402.1 | 222.0 | 56.0 |
| 50,000 baseline | 567.3 | 350.1 | 207.4 |

Both comparison screens now mount at most 200 rows. Filtered names and
records are still held in memory. The index omits unused reverse consumer
masks in the closure view and avoids allocating a full-width bitset for each
leaf. Dense transitive closures can still consume quadratic space. Measure
representative detailed snapshots before changing the storage format.

## Live project

From a checkout with the private provenance backend and TUI installed, run

```sh
python3 contrib/bst-tools/benchmarks/live_project.py --components 200
```

The benchmark copies `doc/examples/first-project` to a temporary directory,
keeps the local import element, adds manual components and two targets,
and changes compiler flags and the targets' dependency types. It invokes
BuildStream to capture both snapshots with resolved inputs, provenance and
YAML history. It then measures loading both files, searching and switching
targets at 80×24 in both closure views and `bst-review`. The latter includes
model construction in its opening time. No build runs. The original checkout
is untouched. This is a controlled example project. Use `graphs.py --snapshots`
to measure the topology and plugin mix of a production project separately.

The Python 3.14 `bst-origin` job logs the measurements as JSON. It checks
that the expected input, history and closure changes were captured and that
search and target switching reach the intended element. Timings have no
fixed pass threshold.

## Dependency ranking

Run `python3 contrib/bst-tools/benchmarks/graphs.py --size 50000 --optimize --views`
to include the optimizer on the first graph. The `optimization_ms` interval
covers all three rankings, including the alternative paths, with one synthetic
one-second sample per node. File reads, generating the samples, optional edit
simulations and JSON serialization are outside the interval. The peak memory
figure covers the entire benchmark process.

A local Python 3.12 run on the generated graph (50,000 elements, 74,994 edges)
took 1.62 s for the rankings. The two requested roots shared 49,998 dependencies.
Removing individual edges yielded 25,002 cuts with nonempty exclusive work and
four potentially redundant roles. Use these counts as a reproducibility check.

## Snapshot series

Run `python3 contrib/bst-tools/benchmarks/graphs.py --size 50000 --series`
to change every key in the generated graph and then restore the original
keys. The timer includes reading three JSON snapshots, building both rankings
and aggregating one synthetic one-second measurement per element. Generation
and file writes are excluded. A local Python 3.12 run took 6.00 s for the
two transitions, 49,998 changed dependencies and 100,000 changed key events.
This stresses the analyzer independently of actual cache hits.

## Snapshot storage

Run from the repository root. The first two commands generate strict version 3
snapshots with cache states, resolved inputs and two history steps per entry.
The last command converts an existing chronological series in a temporary
directory. Omit `--compare` to time the original files as supplied.

```sh
python3 contrib/bst-tools/benchmarks/storage.py --size 1000 --count 12
python3 contrib/bst-tools/benchmarks/storage.py --size 200 --count 100
python3 contrib/bst-tools/benchmarks/storage.py --compare before.json after.json
```

The [live project benchmark](#live-project) also compares all three formats
on a pair captured by BuildStream in the Python 3.14 `bst-origin` job.
Each operation runs in a fresh process. Times include reading, decoding,
validation of loaded sections and the requested analysis. Generation,
conversion and interpreter startup are excluded. Peak RSS includes the
interpreter. The benchmark checks the node, path and interval counts across
formats. `tests/tree/test_storage.py` compares complete reports on mixed formats.

Local Linux measurements on Python 3.12.16, medians of three runs on the same
12 files of 1,000 elements each. Cells show **milliseconds / peak MiB**.
The pair loads all data in the first two snapshots. The path query reads
the first graph. The series analyzes all 11 adjacent transitions.

| Storage | Total bytes | Full pair | One path | Series |
| --- | ---: | ---: | ---: | ---: |
| JSON before P12 (`11ce8b5`) | 79,110,768 | 236.8 / 59.0 | 117.6 / 37.8 | 1,626.4 / 59.6 |
| JSON | 79,110,768 | 220.1 / 65.2 | 86.8 / 38.3 | 1,149.3 / 53.0 |
| gzip JSON | 1,022,256 | 119.5 / 49.7 | 73.6 / 35.2 | 990.8 / 37.5 |
| Packed | 831,094 | 191.7 / 47.2 | 5.1 / 18.4 | 187.8 / 23.1 |

On a second workload of 100 snapshots with 200 elements each, one run over
99 intervals took 1,615.8 ms / 24.9 MiB for JSON, 1,614.4 ms / 22.6 MiB
for gzip and 312.7 ms / 18.2 MiB for packed storage. Total file sizes
were 131,856,400, 1,869,553 and 1,502,268 bytes respectively.

These inputs repeat many strings. Real compression ratios depend on the
project and filesystem cache state affects timings. Plain JSON remains
the default for interchange. Its full-pair peak grew in this sample.
Gzip was fastest for reading all history. Packed files use the persistent
ZIP directory to skip entire sections, which helped both path queries and
series analysis. Both operations still traverse the graph. A separate
per-element index would require maintaining another copy or invalidating a
cache after updates. Revisit it if workloads need random access to individual
histories. These measurements are observations, not CI timing thresholds.

### Live project and larger graph

A [Python 3.14 CI run](https://github.com/Mephistophiles/buildstream/actions/runs/52259057135/job/161608174115)
captured a pair of 203-element snapshots from the example project with
BuildStream and full YAML history. A second local run used the synthetic
generator with `--size 10000 --count 2`. Each row is one observation.
The same **milliseconds / peak MiB** convention applies.

| Workload | Storage | Total bytes | Full pair | One path | One interval |
| --- | --- | ---: | ---: | ---: | ---: |
| Live | JSON | 35,872,282 | 428.3 / 121.9 | 244.1 / 71.9 | 488.5 / 90.4 |
| Live | gzip JSON | 1,667,366 | 424.0 / 108.5 | 230.3 / 65.2 | 454.7 / 76.9 |
| Live | Packed | 1,325,787 | 511.6 / 100.5 | 3.0 / 22.4 | 27.8 / 25.9 |
| Generated | JSON | 131,850,128 | 2,255.9 / 376.8 | 1,191.0 / 230.7 | 2,574.3 / 251.6 |
| Generated | gzip JSON | 1,609,406 | 2,010.2 / 377.6 | 1,234.1 / 199.6 | 2,442.6 / 252.2 |
| Generated | Packed | 1,335,091 | 2,064.6 / 327.2 | 45.1 / 31.7 | 331.0 / 71.3 |

On the live pair, processing every history block in the packed files took
longer than reading plain JSON. The lower peak memory and faster selective
reads matter most for queries that can skip the provenance section.

## Build trace probe

Use an isolated Linux test environment with BuildStream 2.8.2, BuildBox,
bubblewrap, Clang, LLD, Ninja and strace installed. The fixture copies
distribution binaries from `/usr/bin` or `/bin` and their shared libraries.
The Linux CI job installs these packages. GNU time adds peak RSS when
available. Run from the repository root with Python assertions enabled.

```sh
python3 contrib/bst-tools/benchmarks/trace_build.py --stage-only
python3 contrib/bst-tools/benchmarks/trace_build.py
```

The first invocation composes two header artifacts without running a shell.
The second builds a tiny C object and links it with LLD. Use `--no-strace`
to isolate the BuildStream hooks when syscall tracing is unavailable.
The same tool inventory is staged for both compilation modes.

Each invocation compares independent ordinary and observed builds and a
warm repeat. JSON on stdout includes per-run timings, identity, file hashes,
stage records and positive input observations. A failed build, mismatched
outputs or a missing expected witness fails the experiment. The probe counts
bytes in the hook stream and syscall lines separately. The timing window
covers the build command, excluding checkout and log analysis.

The fixture uses one compilation action with known paths and no overlapping
providers. The observer retains only allowlisted paths in the report.
The temporary BuildStream job log contains raw fixture syscall output.
The project and its private caches are removed at the end of the run.
Keep the probe isolated from real projects and shared artifact remotes.
See [results and limitations](../BUILD_TRACE.md#first-experiment).

## SBOM integration checks

Run these Linux checks from the repository root with the installed commands.

```sh
python3 contrib/bst-tools/benchmarks/sbom_live.py
python3 contrib/bst-tools/benchmarks/sbom_lto.py
```

The first probe uses the build tracing environment above, `bst-elf` and
`pyspdxtools` to validate the image inventory, SPDX export and regression
check. The second runs independently of BuildStream. It needs Clang, LLD,
llvm-ar, GCC with C++ support, gcc-ar and GNU binutils. It links C and C++
symbols through a library script in three optimization modes. It searches
the three saved reports together and checks that distinct debug builds
with identical stripped contents appear only as possible origins.

## Review, suggestions and size

Run from `contrib/bst-tools` with the TUI extra installed. Use a fresh process
for each case. To compare revisions, run the same script against each package
by changing `PYTHONPATH` to point to its `src` directory.

```sh
for case in review switch top all du; do
    python3 benchmarks/resources.py "$case" --size 1000
done
```

The table shows medians of three runs on Linux with CPython 3.12. Time covers
the operation after imports and fixture generation. Peak RSS includes the
whole process. The baseline is [07fc2ea](https://github.com/Mephistophiles/buildstream/commit/07fc2ea9d8434ff739cd22a1064c69aaf421b711).

| Case | Baseline ms | P20 ms | Baseline peak MiB | P20 peak MiB | Operation | Before | After |
| --- | ---: | ---: | ---: | ---: | --- | ---: | ---: |
| Review initialization | 42.79 | 41.11 | 39.8 | 39.3 | Key indexes | 4 | 2 |
| Switch pair | 19.88 | 21.68 | 41.3 | 40.7 | Key indexes | 4 | 2 |
| Suggest 10 | 119.76 | 30.78 | 27.4 | 27.2 | Adjacency builds | 35 | 3 |
| Suggest all | 9,752.28 | 32.28 | 29.4 | 28.3 | Adjacency builds | 3,005 | 3 |
| Size on a chain | 527.92 | 6.67 | 26.4 | 26.5 | Manifest scans | 505,505 | 5,005 |

Review constructs the full app on a strict pair with changed keys. Switching
loads an in-memory pair, installs the comparison and updates the context.
Both exclude terminal rendering and disk I/O. Fewer index builds did not
produce a consistent time improvement for switching.

Suggestion cases use one consumer with 1,000 direct build inputs and no
timing history or rebuild explanation. With those options, each candidate
still requires scheduling or propagation through a modified graph. The size
case has 1,000 edges and one distinct file per element. P20 used general
traversal for multiple roots and build scope. [P63](#multi-target-artifact-sizes)
extends chain reuse to those cases. Missing-element
lists and the report itself can still grow quadratically. Regression tests
check work counts and report equality independently of wall time.

## Saved SBOM reports

[Direct, cold and warm queries](sbom-index.md) for 1, 10 and 100 images.

## Usage analysis

Run the [usage benchmark](usage.py) with the base installation from the
repository root. It uses generated graphs and a temporary journal.

```sh
python3 contrib/bst-tools/benchmarks/usage.py
```

These measurements use CPython 3.12.16 on Linux. Both revisions ran the
same script in a fresh process. The baseline is [P35](https://github.com/Mephistophiles/buildstream/commit/506e3c43854395f7bc4bd7742fb2367afaa4c4f1).
Each output line is a JSON object. Elapsed time is informational.

### Shared runtime chain

One consumer has N direct build inputs. Each input depends at runtime on
the first of N libraries in a chain. A visit counts a lookup of a node's
original adjacency list in `_routes`. The count excludes passes over the
local integer graph for cycle detection and root propagation. It is the
same whether the last library alone or every library was staged.

| Inputs | Nodes | Edges | Visits before | Visits after |
| ---: | ---: | ---: | ---: | ---: |
| 250 | 501 | 749 | 62,751 | 501 |
| 500 | 1,001 | 1,499 | 250,501 | 1,001 |
| 1,000 | 2,001 | 2,999 | 1,001,001 | 2,001 |

The following counts are identical on both revisions. Path entries count
element names in returned example paths, including the direct paths.
Root entries count names across the staged providers' `build_roots` lists.
Each component propagates a bitset whose width depends on the number of
inputs. The evidence itself can still grow quadratically.

| Inputs | Last library, path entries | Last library, root entries | All libraries, path entries | All libraries, root entries |
| ---: | ---: | ---: | ---: | ---: |
| 250 | 752 | 250 | 32,375 | 62,500 |
| 500 | 1,502 | 500 | 127,250 | 250,000 |
| 1,000 | 3,002 | 1,000 | 504,500 | 1,000,000 |

### Filtered journals

Every case returns one selected input and 842 bytes of compact JSON
including the final newline. The consumer case adds repeated opens in
another concurrent attempt. The provider case adds repeated opens of a
different provider's file in the selected attempt. The number of distinct
staged paths stays fixed. Peaks are bytes of Python allocations measured
by `tracemalloc` around `analyze`, excluding journal generation and result
serialization. Interpreter caches can affect small peaks.

| Filter | Unrelated events | Journal bytes | Peak before | Peak after |
| --- | ---: | ---: | ---: | ---: |
| Consumer | 0 | 1,394 | 16,776 | 17,042 |
| Consumer | 10,000 | 891,394 | 3,444,078 | 859,400 |
| Consumer | 100,000 | 8,901,394 | 30,263,423 | 853,726 |
| Provider | 0 | 984 | 13,110 | 13,677 |
| Provider | 10,000 | 770,984 | 3,011,424 | 23,301 |
| Provider | 100,000 | 7,700,984 | 29,463,314 | 22,425 |

Memory still depends on attempt IDs, active path ownership, retained
actions and evidence. The [regression tests](../tests/tree/test_usage_scaling.py)
check that hidden observations can be released before an attempt ends
and compare filtered replay with the full report and validation errors.

## Dependency review memory

Run the [P51 benchmark](usage_summary.py) and the [P36 benchmark](usage.py)
from the repository root with the base installation.

```sh
python3 contrib/bst-tools/benchmarks/usage_summary.py
python3 contrib/bst-tools/benchmarks/usage.py
```

The [A27 fixture](../ARCHITECTURE.md#a27) uses one selected consumer
with two staged providers. Full analysis calls `usage.analyze`. Summary
analysis calls `usage_review.collect`, the shared review path for impact
and optimization. Lint uses its underlying attempt collector. Both modes
report the generator as observed and the library as unobserved. The
summary selects only `lib.bst` for review.

The tables show a run with CPython 3.12.16 on Linux. Each pair uses the
same in-memory journal. Timing and peak Python allocations (`tracemalloc`)
include replay and analysis, excluding journal construction, graph loading
and serialization. Times vary with machine load and tracing overhead.
Result size counts bytes from `json.dumps(result, sort_keys=True)` on ASCII
data. Retained inputs count both input and file events at replay return.
A [weak reference test](../tests/tree/test_usage_summary.py) separately
checks release before the attempt ends.

### Repeated and distinct observations

Repeated events use one generator path in one syscall action. This stresses
replay because live capture normally coalesces identical observations.
The distinct case stages one generator path per observation. Both include
one additional library path. Active paths count ownership entries across
open attempts at the busiest point in the generated workload.

| Paths | Inputs | Active paths | Mode | Retained inputs | Peak bytes | Result bytes | ms |
| --- | ---: | ---: | --- | ---: | ---: | ---: | ---: |
| Repeated | 100 | 2 | full | 100 | 61,982 | 19,156 | 9.27 |
| Repeated | 100 | 2 | summary | 0 | 26,197 | 491 | 8.50 |
| Repeated | 10,000 | 2 | full | 10,000 | 3,070,824 | 1,781,356 | 1,038.05 |
| Repeated | 10,000 | 2 | summary | 0 | 32,041 | 491 | 920.14 |
| Repeated | 100,000 | 2 | full | 100,000 | 30,242,326 | 17,801,356 | 9,078.09 |
| Repeated | 100,000 | 2 | summary | 0 | 43,093 | 491 | 9,744.22 |
| Distinct | 100 | 101 | full | 100 | 61,143 | 19,448 | 12.55 |
| Distinct | 100 | 101 | summary | 0 | 35,123 | 491 | 12.98 |
| Distinct | 10,000 | 10,001 | full | 10,000 | 4,798,362 | 1,830,250 | 1,191.43 |
| Distinct | 10,000 | 10,001 | summary | 0 | 876,236 | 491 | 1,089.96 |
| Distinct | 100,000 | 100,001 | full | 100,000 | 40,977,574 | 18,390,251 | 11,916.21 |
| Distinct | 100,000 | 100,001 | summary | 0 | 12,157,057 | 491 | 11,755.39 |

Before P51 the same 100,000 repeated observations took 30,247,671 peak
bytes in the collector on [P50](https://github.com/Mephistophiles/buildstream/commit/0975cc5d67f63312c9a68769c93c59196d0a2583).
The 491-byte decision is unchanged. With fixed ownership, the summary
retains no input events and stays below 44 KiB across these runs.
Each record still requires parsing and validation. The distinct case
also pays for the ownership map until the attempt closes.

### Concurrent attempts

Eight attempts each stage 1,250 generator paths and a library path.
The same names in two active attempts need independent ownership maps.
The sequential case finishes each attempt before the next starts. The
overlapping case defers all eight finishes. Both journals are 1,110,819 bytes.

| Active attempts | Active paths | Mode | Retained inputs | Peak bytes | Result bytes | ms |
| ---: | ---: | --- | ---: | ---: | ---: | ---: |
| 1 | 1,251 | full | 10,000 | 4,117,369 | 1,827,547 | 1,175.07 |
| 1 | 1,251 | summary | 0 | 199,648 | 2,843 | 1,134.05 |
| 8 | 10,008 | full | 10,000 | 4,817,045 | 1,827,547 | 1,059.94 |
| 8 | 10,008 | summary | 0 | 1,868,725 | 2,843 | 975.48 |

### P36 rerun

The [shared runtime chain](#shared-runtime-chain) retained the same path
and root entry counts. For both sparse and dense staging, 250, 500 and
1,000 direct inputs required 501, 1,001 and 2,001 adjacency visits on
both revisions. Each filtered report kept one input and serialized to
910 bytes on both revisions. Earlier P36 measurements above predate
additional report fields.

| Filter | Unrelated events | P50 peak bytes | P51 peak bytes |
| --- | ---: | ---: | ---: |
| consumer | 0 | 16,516 | 17,221 |
| provider | 0 | 13,450 | 13,762 |
| consumer | 10,000 | 861,153 | 859,231 |
| provider | 10,000 | 22,751 | 27,759 |
| consumer | 100,000 | 857,986 | 858,469 |
| provider | 100,000 | 25,804 | 24,000 |

## Live dependency paths

From the repository root run the same [driver](dependency_paths.py) against
the base installation of each revision. It uses synthetic dependency
lists and needs no running BuildStream project.

```sh
python3 contrib/bst-tools/benchmarks/dependency_paths.py
```

The [A20 fixture](../ARCHITECTURE.md#a20-live-paths-retain-a-full-predecessor-map-per-root)
has N targets with build edges to the first of N libraries in a runtime
chain. The disjoint fixture gives each target its own library and no
runtime edges. The first query asks for library zero, the repeat asks for
it again and the third query switches to library one. The driver checks
every returned path and prints one JSON record per query.

### First query

These are CPython 3.12.16 measurements on Linux with
[19c69f6](https://github.com/Mephistophiles/buildstream/commit/19c69f60a9f3bab114f0852a15d3ffffa70f13c0)
as the baseline. Peaks count traced Python allocations from construction
through the first response, including the result, excluding fixture
generation and validation. Setup and query timings are separate in the
JSON output. Wall time varies with machine load.

| Shape | Roots | Old predecessor entries | New index edges | New route entries | Peak bytes before | Peak bytes after |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Shared | 250 | 62,750 | 499 | 251 | 1,670,968 | 152,600 |
| Shared | 500 | 250,500 | 999 | 501 | 6,579,704 | 303,016 |
| Shared | 1,000 | 1,001,000 | 1,999 | 1,001 | 26,133,720 | 605,144 |
| Shared | 2,000 | 4,002,000 | 3,999 | 2,001 | 104,135,832 | 1,205,424 |
| Disjoint | 250 | 500 | 250 | 2 | 70,344 | 66,448 |
| Disjoint | 500 | 1,000 | 500 | 2 | 137,832 | 129,624 |
| Disjoint | 1,000 | 2,000 | 1,000 | 2 | 273,368 | 256,032 |
| Disjoint | 2,000 | 4,000 | 2,000 | 2 | 542,496 | 508,840 |

The old forward BFS expanded one state per predecessor entry during
construction. The new implementation visits 2N forward states on the
first query in both fixtures. It indexes incoming edges once per reachable
phase, then searches backwards from the destination. Each reverse visit
produces one next-hop entry, including the terminal state. Edge ranks
preserve forward BFS tie breaking. A target revisited through a runtime
edge has its own state in build scope.

### Repeated queries

For 1,000 roots the new implementation produced these counts. Each
subsequent peak starts with the retained index and the last query's
next-hop map. The previous response has already been released.

| Shape | Query | Forward visits | Reverse visits | Paths | Names in paths | Peak bytes |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Shared | First | 2,000 | 1,001 | 1,000 | 2,000 | 605,144 |
| Shared | Repeat | 0 | 0 | 1,000 | 2,000 | 606,433 |
| Shared | Different | 0 | 1,002 | 1,000 | 3,000 | 662,756 |
| Disjoint | First | 2,000 | 2 | 1 | 2 | 256,032 |
| Disjoint | Repeat | 0 | 0 | 1 | 2 | 256,211 |
| Disjoint | Different | 0 | 2 | 1 | 2 | 257,255 |

For multiple roots, the index and one cached destination take O(V + E)
space for V reachable states and E scoped edges. Each different destination
can require another O(V + E) reverse search. Returning paths also scans the
roots and copies the requested names. A query for the last shared library
can still emit quadratic output. Short disjoint searches can take longer
than eager per-root lookup and keep more memory between calls. For
example, the old disjoint repeat peaked at 195,435 bytes for 1,000 roots.
For a single root the first lookup builds one forward tree shared by all
destinations. Construction alone performs no live graph traversal.

[Regression tests](../tests/tree/test_dependency_paths.py) compare live
queries, saved snapshots and an independent search on generated graphs.
They check visit and storage counts without timing thresholds.

## Impact consumers

Run [impact_consumers.py](impact_consumers.py) from a checkout containing
the driver. To compare with [P52](https://github.com/Mephistophiles/buildstream/commit/d68cbfb06550d30ccfaf32f59a3172826d52843a),
use the same Python environment with each revision's source directory
on `PYTHONPATH`. No project or CAS is needed.

```sh
previous=$(mktemp -d)
git archive d68cbfb contrib/bst-tools/src | tar -x -C "$previous"
driver=contrib/bst-tools/benchmarks/impact_consumers.py
PYTHONPATH="$previous/contrib/bst-tools/src" python3 "$driver" > before.jsonl
PYTHONPATH=contrib/bst-tools/src python3 "$driver" > after.jsonl
```

The driver queries the same graph twice in build scope. Compare the
`sha256` fields in corresponding rows to check the entire JSON result.
All 32 reports matched on Linux with CPython 3.12.16. Each call rebuilds
its own index, so first and repeated queries have identical counts.
The `ms` field includes instrumentation and adjacency construction.
Visit counts exclude adjacency construction, sorting and rendering.

### Shared chain

In [A29](../ARCHITECTURE.md#a29) each target builds against the first of
N libraries in a runtime chain. For a query at that first library, the
old search visited all N libraries per target. The new reverse search
expands just that library and examines N incoming build edges. Their
sources are initial states and cannot have predecessors in build phase.
Each forward search visits the target and the library.

| Targets | Old forward | Old reverse | New forward | New reverse | Indexed states | Indexed edges |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 250 | 62,750 | 500 | 500 | 1 | 251 | 250 |
| 500 | 250,500 | 1,000 | 1,000 | 1 | 501 | 500 |
| 1,000 | 1,001,000 | 2,000 | 2,000 | 1 | 1,001 | 1,000 |
| 2,000 | 4,002,000 | 4,000 | 4,000 | 1 | 2,001 | 2,000 |

Old visits count states dequeued in each search, including terminal
build predecessors in reverse. New visits count states whose adjacency
is read. The largest per-target predecessor map drops from N + 1 to two
entries. The response still has N target rows, 2N path names and N
direct consumers.

### Other destinations and cycles

The disjoint fixture gives each target its own library. The deep query
selects the final library in the shared chain. The cycle adds a runtime
edge from the last library to the first and queries the first library.
These results use 2,000 targets. Consumer entries count both direct and
transitive names across all target rows.

| Graph | Forward | Reverse | Indexed states | Indexed edges | Largest target map | Path names | Consumer entries |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Disjoint | 2 | 1 | 2 | 1 | 2 | 2 | 1 |
| Deep | 4,002,000 | 2,000 | 4,000 | 3,999 | 2,001 | 4,002,000 | 4,000,000 |
| Cycle | 4,002,000 | 2,000 | 4,000 | 4,000 | 2,001 | 4,000 | 4,000,000 |

The incoming adjacency, one scope's filtered edges and one target's
predecessors take O(V + E) auxiliary space. A reverse search can include
states outside the selected targets. Only states reached from a given
target contribute to its row. Dense or cyclic graphs can still require
many forward edge visits per target. Even a short path in a cycle can
have a quadratic number of reported consumers across targets.

[Regression tests](../tests/tree/test_impact_consumers.py) compare each
scope with an independent fixed-point calculation and enforce counts
without wall-clock thresholds.

## Multi-target artifact sizes

[Size driver](size.py) for [A39](../ARCHITECTURE.md#a39). Run from the
repository root using the same Python interpreter for both revisions.
Each invocation measures 250, 500, 1,000 and 2,000 targets in build scope.
Each target has one build edge. On the shared graph it leads to the
first library of an N-library runtime chain. On the disjoint graph each
target has its own library.

```sh
previous=$(mktemp -d)
git archive 6adde4d contrib/bst-tools/src | tar -x -C "$previous"
driver=contrib/bst-tools/benchmarks/size.py
for data in empty files missing; do
    PYTHONPATH="$previous/contrib/bst-tools/src" python3 "$driver" --data "$data" > "before-$data.jsonl"
    PYTHONPATH=contrib/bst-tools/src python3 "$driver" --data "$data" > "after-$data.jsonl"
done
```

All 24 pairs of full JSON reports had identical `sha256` values on
Linux with CPython 3.12.16. The table uses empty manifests to isolate
graph and report costs. Visits count forward adjacency lookups, excluding
construction. Times and Python allocation peaks include adjacency
construction, report creation and instrumentation. They exclude fixture
generation, provider I/O and JSON serialization. These are single runs.

| Graph | Targets | P62 visits | P63 visits | P62 peak MiB | P63 peak MiB |
| --- | ---: | ---: | ---: | ---: | ---: |
| Shared | 250 | 94,125 | 1,250 | 2.79 | 0.78 |
| Shared | 500 | 375,750 | 2,500 | 17.34 | 1.58 |
| Shared | 1,000 | 1,501,500 | 5,000 | 34.60 | 3.07 |
| Shared | 2,000 | 6,003,000 | 10,000 | 256.73 | 6.09 |
| Disjoint | 250 | 750 | 1,000 | 0.78 | 0.75 |
| Disjoint | 500 | 1,500 | 2,000 | 1.57 | 1.51 |
| Disjoint | 1,000 | 3,000 | 4,000 | 3.11 | 2.99 |
| Disjoint | 2,000 | 6,000 | 8,000 | 6.28 | 5.92 |

At 2,000 targets the shared case took 49,087.8 ms before and 280.6 ms
after. The disjoint case took 236.0 and 272.3 ms respectively. Disjoint
libraries get an extra visit to classify their chain, with no common
suffix to reuse. [Tests](../tests/tree/test_size_graphs.py) enforce
linear budgets for graph visits, manifest scans and traced memory on
these fixtures. Timing varies by host.

- `manifests` counts input inventories. `scans` counts in-memory iterations
  over those inventories. `files` counts file entries visited. With
  `--data files` each manifest contains one file, distributed across 31
  digests. For 4,000 manifests the shared case dropped from 10,015,000
  file visits to 18,000. The disjoint case dropped from 22,000 to 20,000.
- `retained` and `peak` are traced bytes at return and at peak.
  `rows` counts root and element rows. `missing` counts repeated missing
  names across these rows, excluding total and coverage. With 2,000
  shared targets and all library manifests absent, 6,000 rows contained
  10,003,000 missing names. The serialized report occupied 107,249,520
  bytes in the driver's JSON encoding. Sharing metric records in memory
  still leaves all those names in the output.
- General graphs can require a traversal for each branching or cyclic
  closure and its ancestors. Only one such traversal is retained at a
  time. Sorting and emitting missing names can dominate incomplete reports.

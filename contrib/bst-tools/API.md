# Python API and JSON contracts

Use [`bst_tree.api`](src/bst_tools/tree/api.py) from Python. From other languages,
run an installed command and consume the [JSON schemas](src/bst_tools/tree/report-schemas.json).
The [executable examples](tests/tree/contracts/cases.json) pair exact arguments
and exit codes with expected values at JSON Pointers. Each example runs
relative to [the fixtures directory](tests/tree/contracts).

## Version policy

- `bst_tree.api.API_VERSION` is **1**. Within that major version, supported
  imports, documented calls and their meaning remain available. New names
  and optional arguments can be added. Import public names explicitly.
  Implementation modules, private helpers and UI classes may change.
- Choose the JSON contract by **executable name and integer `format_version`**.
  Snapshot versions 1, 2 and 3 and build history versions 1 and 2 are
  supported. All other reports use version 1.
  An API version, a distribution version and a packed snapshot's
  `storage_version` are separate numbers.
- Producers can add optional report fields. Consumers should read the fields
  they use, tolerate additional report evidence and reject unknown versions.
  Removing a documented field, changing its type, units or meaning, or
  changing a required discriminator requires a new report version. Preserve
  the old contract fixtures when adding a version.
- Exact text, translated diagnostics, object key order, whitespace, example
  filenames and measured timings are outside the contract. Array order
  matters for dependency paths, ordered builds and chronological series.
  Compare elements by full junction-qualified name. A group ID identifies
  a cause within one report only.

## Python interface

The base installation works offline without BuildStream, Textual, CAS
or a JSON Schema validator. Live capture runs the external `bst` command.
Use Python 3.10 or later.

```python
from bst_tree import api

if api.API_VERSION != 1:
    raise RuntimeError("Unsupported bst_tree API")

before = api.read_snapshot("before.json")
after = api.read_snapshot("after.bstsnap")
delta = api.compare(before, after)
print(delta["summary"])

closure = api.SemanticDiff(before, after).report("run")
if api.has_semantic_changes(closure):
    print(closure["targets"])

result = api.lint(after, api.policy(), baseline=before, fail_on="warning")
raise SystemExit(int(result["failed"]))
```

The following names are exported from `bst_tree.api`. Pass sequences of
element names for `targets` and use keyword arguments for options. Omitted
targets normally use the snapshot roots. Comparisons use common roots and
report changes to the requested target set where applicable.

| Public calls | Result and conventions |
| --- | --- |
| `capture(targets, directory=None, options=(), *, detailed=False, cache_state=False, provenance=False, history=False)` | Live strict `Graph`. Project options are name/value pairs. History requires provenance. `timeout` and `output_limit` bound each subprocess. |
| `read_snapshot(path, *, level="full")`, `write_snapshot(graph, path, *, storage=None)` | Read a `Graph` or write it atomically. `"-"` uses standard streams. Levels are `graph`, `details` and `full`. Storage choices are `json`, `gzip` and `packed`. |
| `Graph.from_dict(data)`, `graph.as_dict()`, `graph.format_version` | Validate a decoded snapshot, get its JSON representation, or inspect its loaded version. Use full reads for conversion. Writing a projection omits the unloaded evidence. |
| `graph.scoped(scope)`, `graph.paths_to(element)`, `graph.edge_evidence(parent, child)` | Scoped graph, one shortest path per reaching root, or a declaration with roles and optional origin. |
| `query_graph(graph, command, *, scope="all", ...)` | `tree` accepts `match`. `rdeps` accepts `direct`. All except `tree` require `element`. `path`, `chains` and `rebuild` also require `source`. `chains` accepts a positive `max_chains`. |
| `write_query(report, path)`, `replay_query(graph, path, *, command=None)` | Save a request from `query_graph` or rerun it against a full graph. An optional command must match the saved query. |
| `compare(old, new, fields=None)`, `has_changes(delta)` | Declared graph difference and its CI predicate. |
| `SemanticDiff(old, new, targets=None).report(scope="all")`, `has_semantic_changes(report)` | Closure comparison and its CI predicate. Optional `show_all` includes unchanged members. |
| `explain_keys(old, new, *, history=False, grouped=False, ...)`, `explain_why(graph, element, *, targets=None, scope="all")` | Candidate key-change evidence or dependency paths and introducing declarations. |
| `consumers(graph, element)`, `compare_impact(old, new)`, `removal_impact(graph, ...)`, `has_impact(report)` | Impact reports and their CI predicate. Pass `targets` and `scope` to select a view. |
| `simulate(graph, *, targets=None, remove=(), remove_edges=(), remove_roles=())` | Graph with in-memory edits. Edges are pairs. Role edits are triples of consumer, dependency and `build` or `run`. The result clears cache observations. |
| `policy(path=None)`, `lint(graph, rules, targets=None, fail_on="error", *, baseline=None, history=None, sizes=None, strict_context=False, traces=None, baseline_traces=None, max_bytes=67108864, max_total_bytes=268435456)` | Load policy rules and evaluate them. `sizes` takes a pair of `read_sizes(path)` results, baseline first. For `unused-build-dependency`, pass iterables of binary journal streams as `traces` and (when comparing) `baseline_traces`. Use `failed` for CI. With `strict_context=True`, missing core fields, plugin evidence on only one side or conflicting context raise `ValueError`. |
| `read_history(path)`, `estimate(elements, history)` | History v1 rows are unscoped. For v2, each returned row carries the shared `context`. Pass rows intact as `history` to planners and optimizers. Mixed contexts raise `ValueError`. |
| `plan(graph, targets=None, *, deps="run", cold=False, retry_failed=False, history=None, jobs=None)` | Predicted jobs and optional timing. Capture cache state or request a cold plan. A worker count requires history. |
| `analyze_runs(pairs, ...)`, `audit(pairs, ...)` | Timing and cache reports. Supply chronological pairs of snapshot paths and distinct main log paths. |
| `optimize(graph, targets=None, ...)`, `trends(paths, targets=(), ...)` | Single-graph rankings or trends across ordered strict snapshots. Both accept `history`, `limit`, `explain` and explicit removals. Single graphs support `suggest=True` or `suggest_build=consumer`. With the latter, pass `traces` as an iterable of open binary JSONL streams to constrain edits by recorded usage. The caller owns the streams. |
| `ReleaseInputs(scope, bundles, *, assembly=None, expectations=None, attachments=(), traces=())` | Bind one pinned scope to local directories and optional packaging evidence. |
| `compare_releases(before, after, *, ...)` | [Compare two offline collections](#offline-release-comparisons) and return the v1 report with its CI decision. |
| `report_schema(command, version=1, *, mode=None, framing="json")` | An independent JSON Schema with local references. Unknown or ambiguous combinations raise `ValueError`. |
| `output_contracts()` | Additional document and JSON Lines modes. See [output modes](#output-modes-and-streams). |
| `validate_stream(command, stream, *, mode=None, version=1, record_limit=None, total_limit=None, validate_record=None)` | Check a binary JSONL stream and return its terminal summary. An optional callable can validate each decoded record. |

A graph exposes `targets`, `metadata`, `nodes` and `edges`. Edges map
`(consumer, dependency)` to a frozen set containing `build`, `run` or both.
`details`, `provenance` and `cache_state` can be `None`. Treat graphs and
their nested values as read-only. Scoped graphs and simulations may share
unchanged data. Simulations retain nodes that can still serve other targets.
They cannot predict new cache keys or prove that removing a dependency is safe.

The scope `all` follows both roles. The scope `run` follows runtime edges.
The scope `build` takes one build edge followed by zero or more runtime
edges. Paths include both endpoints. For a filtered tree or reverse query,
the embedded graph may be empty. A stored snapshot requires a nonempty
graph and valid targets.

Python calls return data. Catch `ValueError`
for invalid data, unsupported versions and failed analyses, and `OSError`
for file access failures. Keep programmer errors visible. Pass valid names,
scopes and positive limits. Some analyses require an acyclic graph.

## Saved graph queries

```python
report = api.query_graph(before, "paths", scope="build", element="lib.bst")
api.write_query(report, "paths.json")
updated = api.replay_query(after, "paths.json", command="paths")
```

Pass an unscoped graph to `query_graph`, `replay_query` and `write_snapshot`.
These calls raise `ValueError` for a `graph.scoped("build")` or
`graph.scoped("run")` view. A rejected snapshot write leaves its destination
untouched. Use `scope=` on the query. A view's `as_dict()` and a report's
embedded `graph` describe declarations only. Older snapshots of filtered
views carry no information from which to recover their original scope.

A saved request is a separate UTF-8 JSON file. Use a filename other than
`-`. The v1 fields are `kind` (`graph-query`), `format_version` (1),
`query`, `scope`, a nonempty list of unique `requested_targets` and the
command parameters listed for `query_graph` above. Only `match` is optional
for its command. Pair queries use `[source]` as their targets. Unknown fields,
duplicate keys and unsupported versions are errors.

Replay selects the saved roots from the supplied nodes and recomputes the
report. Every named root and endpoint must exist. Scope `all` still includes
the entire loaded graph. The file contains no results, snapshot location,
project options or build history. Supply the same snapshot for reproducible
results or a newer one to check how the answer changed.

## Offline release comparisons

Use the same [local collections](docs/release-review.md) as `bst-sbom`.
The base wheel includes both calls.

```python
from pathlib import Path
from bst_tree.api import ReleaseInputs, compare_releases

def inputs(directory):
    root = Path(directory)
    bundles = [(alias, root / (alias + "-dir")) for alias in ("base", "sdk", "product")]
    return ReleaseInputs(root / "scope.json", bundles)

report = compare_releases(
    inputs("release-42"), inputs("release-43"),
    output="base:img", forbidden=["other/base"], require_complete=True,
)
for gap in report["coverage"]["gaps"]:
    print(gap)
raise SystemExit(report["policy"]["status"])
```

Each side supplies a scope file and a sequence of `(alias, directory)` pairs.
Supply `assembly=plan_path` on both sides for an assembled comparison.
Set `expectations=path` independently on either input to check
[required destinations](docs/release-review.md#required-destinations)
against that scope. `compare_releases(..., index=path)` optionally reuses
a local SQLite index outside both sets of bundle directories. The two
sides share a transaction and keep independent traversal budgets.
Optional `attachments` and `traces` are sequences of `(alias:output, report_path)`
and `(alias:input, journal_path)` pairs. File and directory paths accept
strings or `pathlib.Path`. Each call revalidates the supplied evidence.

Choose one of `output`, `from_release`, `element`, `digest` or
[`cas_variant=(capture_path, package, strong_key, repository, element)`](docs/release-scope.md#follow-a-cached-variant).
The reader accepts `cas-inventory` v1 and `cas-observation` v1. It reads
the capture once with its own timeout before opening the index.
The report's `selector.cas_variant` contains only repository, element
and key. Each search carries its own `cas_variant` evidence. For an
observation, `cas_variant.observation` includes `id`, `sequence` and
`scope`. It omits worker paths, package and aliases.
The
optional `relation` must agree with the inputs, `contained` for intact
archives or `assembled` for two plans. Assembly searches also accept
`source_path` and `member`. Both sides start with independent budgets
using the same `max_depth` (default 16, maximum 64), `max_entries`
(100,000), `max_paths` (default 100, maximum 1,000) and `timeout` (30 seconds).

The returned `sbom-release-comparison` includes both searches, changes,
coverage and [policy results](docs/release-review.md#ci-policies).
When requested, `expectations` maps each supplied side to its manifest
identity and path results. Check `coverage.gaps` for unknown origins.
A `required-path-absent` policy finding has `side`, `output` and `path`
and can occur without a matching change row.
`fail_on_new` and `require_complete` default to false. `forbidden` defaults
to an empty sequence of repository names. A finding or a coverage gap
can produce a report with a nonzero status. Check `policy.status` even
when the call succeeds.

Each search can carry an optional `build_metadata` v1 map under
`build_metadata.builds`, keyed by the scoped build ID in `outputs`.
The comparison's optional [build_metadata](docs/release-review.md#declared-build-metadata)
v1 section groups tool and snapshot differences by build pair. For example,
to find the affected consumers even when the file row is unchanged, use

```python
for build in report.get("build_metadata", {}).get("changes", []):
    for ref in build["routes"]:
        row = report["changes"][ref["change"]]
        print(build["before"], build["after"], ref["role"], row["output"])
```

## Validating reports

The bundled document uses JSON Schema Draft 2020-12. Select an entry
such as `#/$defs/bst-lint-v1` relative to the **whole** document to resolve
references to shared definitions. The root accepts reports in that registry.
Use a command-specific entry for CI. The Python helper selects it for you.
For this example install `jsonschema>=4.18,<5` separately or use the test extra.

```python
import json
import subprocess

from jsonschema import Draft202012Validator
from bst_tree.api import report_schema

result = subprocess.run(
    ["bst-lint", "--snapshot", "after.json", "--baseline", "before.json",
     "--fail-on", "warning", "--format", "json"],
    text=True, capture_output=True,
)
if result.returncode not in (0, 1):
    raise SystemExit(result.stderr or "bst-lint failed")
report = json.loads(result.stdout)
version = report["format_version"]
if type(version) is not int or version != 1:
    raise ValueError("Unsupported lint report version")
Draft202012Validator(report_schema("bst-lint", 1)).validate(report)
if int(report["failed"]) != result.returncode:
    raise RuntimeError("Inconsistent lint result")
raise SystemExit(result.returncode)
```

The schemas describe the wire format. Readers also check invariants such
as valid edge endpoints, complete input coverage, cache-state identities
and consistency between plan groups and job actions. JSON Schema treats
`1.0` as integral. Python readers require the version token to decode as
an integer. Validate it explicitly when consuming untrusted input.

## Output modes and streams

The [mode registry](src/bst_tools/tree/output-schemas.json) adds 16 contracts
to the original document registry. Select by executable, mode, integer
version and framing. For CAS, always pass the subcommand as `mode`.
The two forms of `find` share a name and differ in framing.

| Command | Mode | Framing | How to detect incomplete output |
| --- | --- | --- | --- |
| `bst-diff` | `artifacts` | json | Check `analyses[].status` for `unavailable`, `timeout` or `error` |
| `bst-elf` or `bst-cas elf` | `elf-dependencies` or `elf` respectively | json | Check `coverage.complete` |
| `bst-cas` | `index`, `stats`, `prune`, `find` without targets | json | Check for an error document and the process status |
| `bst-cas` | `index-cache`, [`explore`](docs/cas.md#explore-retained-packages) | json | Check `complete` and `errors` |
| `bst-cas` | [`turnover`](docs/cas.md#rank-cache-turnover-offline) | json | Check for an error document and null interval deltas |
| `bst-grep` or `bst-cas` | `grep`, also `grep-sources` under CAS | jsonl | `match` and `context` records, then a summary with `complete` |
| `bst-blame` or `bst-cas` | `blame`, also `find` with targets under CAS | jsonl | `path` records, then a summary with `coverage.complete` |

For `bst-cas explore --compare`, check `comparison.bindings_available`
before interpreting tree changes and `comparison.sharing_available`
before using `exclusive_bytes_delta`. A partial current scan sets
`comparison` to null. The optional [private inventory](docs/cas.md#private-inventory-format)
is a separate versioned file. The stdout report remains JSON v1.

A successful `explore --observation` adds `observation` with the capture
ID, worker, paths, scope, sequence and scan interval. The offline
`turnover` report lists these captures in order. `intervals[i]` compares
observations i and i+1, and `rows[].deltas[i]` covers that pair for
one package. Missing samples yield null deltas. Use `known_intervals`
to interpret cumulative incoming bytes. Returns are included in arrivals.
`--sort new` orders by `new_bytes`. Both rows and deltas split arrivals
into `new_sole_bytes`, `new_shared_bytes` and `already_present_bytes`.
The first two sum to `new_bytes`. For the global union, `new_bytes`
equals `added_bytes`. Shared package totals overlap. With no adjacent
pair, cumulative arrival fields, `lost_keys` and `changed_keys` are null.
`--sort changed` orders by `rows[].changed_keys`. Each non-null delta
includes [binding counts](docs/cas.md#investigate-a-changed-tree) for
both tree kinds, pairings, identical installed roots and alias rebinding.
Package deltas with retained-key changes add `changed_key_examples`.
Use the exact package, a full key and the endpoint observation with
`cas_variant` to look up declared outputs.

`bst-cache-audit --pressure` adds an optional
[`pressure.ranking`](docs/cas.md#read-the-evidence) with `matched`,
`known_intervals`, `sort` and `rows`. Each row links its sparse
`arrivals` to intervals by `to_sequence`. Use `pressure.summary.new_bytes`
for globally deduplicated arrivals and `new_rebuild_seconds` for verified
later work after concurrent key losses in other packages. These totals
are independent of display filters. `pressure.intervals[].growth` and
`pressure.summary.rebuild_seconds` retain their net-growth definition.

A document error from ELF or CAS can carry `error` and `complete: false`.
Usage failures and fatal diff errors may leave stdout empty. A stream can
contain `error` records. A successful or partial stream ends with exactly
one newline-terminated `summary`. Treat EOF before that record, a partial
line or any trailing records as failure. Always check the process status.

Each JSONL schema describes one record. Its `x-stream` lists record kinds,
the terminal kind and a JSON Pointer for completeness. The Python helper
checks framing, versions and summary counts in one pass. Pass a validator
to check every payload against the schema in the same pass.

```python
from bst_tree import api
from jsonschema import Draft202012Validator

indexed = api.report_schema("bst-cas", mode="find", framing="json")
live = api.report_schema("bst-cas", mode="find", framing="jsonl")
with open("owners.jsonl", "rb") as stream:
    summary = api.validate_stream(
        "bst-cas", stream, mode="find",
        validate_record=Draft202012Validator(live).validate,
    )
if not summary["coverage"]["complete"]:
    raise ValueError("Incomplete artifact search")
```

## Input limits and saved evidence

Readers reject duplicate object keys, non-finite numbers (including
overflowing exponents), malformed UTF-8 and truncated JSON. JSON objects
and arrays can nest up to 256 levels in these readers. Versions and
references are checked by the reader for each format.

| Input | Default limit |
| --- | --- |
| Loader profile, plan, history, size, artifact review, provenance, ELF or SBOM document | 64 MiB per file |
| Link map, resolution file or linker script | 64 MiB per file |
| SBOM reports, baseline, ELF documents and link evidence in one invocation | 256 MiB combined |
| Artifact report attachments in one review | 256 MiB combined |
| `validate_stream` | 8 MiB per record and 256 MiB in total, including newlines |
| [Trace v1](BUILD_TRACE.md#trace-v1) | 64 KiB per record and 64 MiB per journal by default |
| [Dependency review](README.md#reviewing-large-trace-journals) with `lint` or `optimize` | `max_bytes` per journal (64 MiB), `max_total_bytes` per side (256 MiB) |
| [Release input traces](docs/releases.md#shared-input-journals) | Each distinct journal counts once toward the 256 MiB document budget. Up to 100,000 bindings and 1,000,000 work units per operation or comparison side. |

The review limits count bytes read from binary streams, including newlines.
The per-journal allowance resets for each input. Lint checks `traces` and
`baseline_traces` with independent aggregate counters and run ID sets.
Invalid or oversized journals raise `ValueError` before a result is returned.

Tar inventories, streamed archive hashes and compressed snapshots retain
their own limits. For larger JSONL results, pass positive byte counts as
`record_limit` and `total_limit` to `validate_stream`.

Both `bst-sbom --report` and `--baseline` verify member bindings, transform
ambiguity, ELF provider paths, LTO symbols, script inputs and selection
references before reuse. Supplied coverage counts must be nonnegative
integers and agree with the available rows. When a v1 report omits an
optional table, the reader leaves its missing counter unknown. An empty
table establishes zero gaps. These consistency checks do not authenticate
the producer or bind a report to the original archive.

## Report families and exit status

See [CLI conventions](docs/cli.md) for output selection and compatibility.
Use `--format jsonl` for `bst-blame`, `bst-grep` and project `bst-cas find`.
These streams retain `--json` as an alias for JSON Lines.

The [grep search](docs/grep.md#slow-searches-and-diagnostics) and
[blame comparison](docs/blame.md#optional-content-comparison) use
`--timeout SECONDS` per streamed command (default 120). A failed search
can follow valid matches. A failed checkout can leave valid owner rows.
Require the terminal summary, check `complete` or `coverage.complete`
and inspect exit status. The `[stderr truncated]` marker concerns the
diagnostic excerpt only.

Use `--format json` for document reports. `bst-snapshot` and `bst-build-history`
already write JSON by default. For a compressed snapshot, first export it
with `bst-snapshot --from-snapshot FILE --format json`. `bst-browse` and
`bst-review` are terminal applications with no report schema.

Success is **0**. Status **1** is a query or policy result described below.
Status **2** indicates invalid arguments, invalid input, a failed operation or
incomplete evidence where specified. A JSON document is not guaranteed on
status 2. Status **3** indicates a truncated chain search. An interrupted
command normally exits **130**. Keep diagnostics on stderr separate from stdout.
For commands with `--check`, omit the flag for an informational report.

| Executable | Identifying fields and primary data | Nonzero result beyond ordinary errors |
| --- | --- | --- |
| `bst-snapshot` | `targets`, `nodes`, `edges`, `metadata`. v2 adds `details`. v3 adds `provenance`. Optional `cache_state` at any version. | None |
| `bst-print` / `bst-rdeps` | `query` is `tree` or `rdeps`. `roots` and `graph` describe the selected view. Reverse output also lists `consumers`. | Empty view succeeds |
| `bst-path` / `bst-paths` | `path` or `paths` with `paths[].nodes` and typed `edges` | `bst-path` exits 1 for no path. An empty `bst-paths` result succeeds. |
| `bst-chains` | `chains` with `paths`, `max_chains` and `truncated` | 1 for no path, 3 with partial paths when truncated |
| `bst-rebuild-select` | `rebuild` with dependency-first `elements`, `edges` and optional `estimate` | 1 for no selection |
| `bst-why` | `why` with per-target `reachable`, roles and scoped paths | 1 when no requested target reaches the element |
| `bst-graph-diff` | `snapshot_versions`, `metadata`, `nodes`, `edges` and `summary` | `--check` exits 1 on selected fields, edges, nodes or targets changing |
| `bst-closure-diff` | `comparison` is `semantic`. Check `scope`, `targets` and `summary`. | `--check` exits 1 on membership, role or target changes. A retained route alone succeeds. |
| `bst-key-explain` | `records`, `warnings` and optional `groups`. Also embedded as `explanation` in diffs. | `--check` uses the selected declared graph changes |
| `bst-impact` | `impact` with `mode` set to `consumers`, `compare` or `simulate`. [Trace review](README.md#simulating-unobserved-build-roles) adds `usage` to simulations and optionally estimates avoided cold work. | `--check` exits 1 for affected targets, membership or observed key changes. Trace review excludes `--check`. |
| `bst-lint` | `lint` with `failed`, `findings`, optional `baseline`, `usage` and `metrics` | 1 when the configured threshold is reached. Only new non-advisory findings count against a baseline. [Trace warnings](README.md#checking-build-usage-in-ci) are advisory. Context conflicts exit 2. |
| `bst-optimize` | `optimize` with rankings, optional `suggestions`, `usage` and `scenario`, or `optimize-series` with `intervals` | `--check` exits 1 for redundant roles on the original single graph. Trace review excludes `--check`. |
| `bst-build-history` | `measurements` of successful build jobs | Empty history is valid and produces a warning for unrecognized input |
| `bst-sbom` | `sbom` with image `files`, `members`, `transforms`, root-scoped ELF `requirements`, `coverage` and optional `lto`, `scripts`, `selection`, `trace` and `comparison`. [Multi-image search](README.md#searching-multiple-images) and `--needed` emit `sbom-search` with per-image `matches` and `possible`. Release export and validation emit [`sbom-release` v1](docs/releases.md) with manual producer records, archive and native report bindings and input checks. Bundled `sbom` inventories also carry `transport`. An [archive containment query](docs/containment.md) emits `sbom-containment` v1 with per-hop evidence, alternative producers, paths and coverage. [Cross-repository queries](docs/release-scope.md) freeze `sbom-release-scope` v1 and emit `sbom-release-search` v1 with bundle statuses, resolved inputs, alternative producers, grouped paths and coverage. With [`--assembly`](docs/assembly.md), each assembled hop indexes `assembly.history` by `record`. Check `survival` and `controls` separately. The [local index](docs/sbom-index.md) preserves the answer format. Saved reports expose `limits`, release queries include `coverage.limits`. Partial results may exit 0 with `result: "unknown"`. A [release comparison](#offline-release-comparisons) emits `sbom-release-comparison` v1 with both searches and a policy decision. The [SPDX 2.3 export](README.md#exporting-spdx-and-checking-image-regressions) uses its own schema. | Release comparisons exit with `policy.status` (0, 1 or 2). Other valid reports normally exit 0. `--baseline FILE --check` exits 1 for new unresolved requirements or 2 for incomplete or incompatible audits. Invalid evidence exits 2. |
| `bst-usage` | `usage` with [compatibility](README.md#when-trace-evidence-is-comparable), per-attempt `dependencies`, ordered `staged_owners` for `--file`, action and file witnesses, `ambiguous` inputs, [owner candidates](BUILD_TRACE.md#p17-which-dependency-supplied-this-input), coverage and gaps. [Provider statuses](README.md#reviewing-build-dependency-usage) describe one attempt. | Valid journals exit 0 including unobserved inputs and recorded build failures. Invalid inputs and snapshot key mismatches exit 2. |
| [`bst-doctor`](docs/doctor.md) | `doctor` v1 with version and platform metadata, fixed checks and optional redacted journal counters. | Report generation exits 0. With `--check`, blocked or inconclusive tracing exits 1. Input or output errors exit 2. |
| `bst-trace` | `trace` with optional [context](BUILD_TRACE.md#run-context-v1), [per-action syscall coverage](BUILD_TRACE.md#syscall-coverage), `attempts`, `inputs` and optional [owner candidates](BUILD_TRACE.md#p17-which-dependency-supplied-this-input) per attempt, `dropped` and `exit_code`. [The JSONL journal](BUILD_TRACE.md#trace-v1) is separate from the JSON report. | Live capture returns the build exit code. Valid replay exits 0 even for a failed build. Invalid inputs exit 2. |
| `bst-plan` | `plan` with job groups, `complete`, optional `estimate` and `actual`. `--run` emits `build-timing` with ordered `runs`. | `--check` exits 1 for pending or incomplete plans, inconsistent actuals or incomplete run evidence |
| `bst-cache-audit` | `cache-audit` with `runs`, `ranking`, `issues`, `summary` and optional [`pressure`](docs/cas.md#read-the-evidence) | `--check` exits 1 for a nonempty `issues` array |
| `bst-du` | `size` with `total`, per-element metrics and `coverage` | 1 for a complete total over `--check-max`, 2 for incomplete coverage even with partial JSON |
| `bst-inputs` / `bst-source-files` / `bst-artifact-files` | `inspect` with `section` set to `build`, `sources` or `artifacts` | None |
| `bst-origin` | `input-provenance` with selected `elements[].entries` and `unavailable_references` | 2 with partial JSON when referenced evidence is unavailable |

## Unknown values and measurements

- A missing optional section means it was not requested or captured.
  `null` means the value is unavailable or inapplicable. A measured **0**
  is valid. Empty lists can be complete. Never replace a missing duration
  or byte count with zero to pass a gate.
- Time is in seconds. `resolution_seconds` describes measurement precision.
  `covered` counts timed jobs. `known_seconds` is the measured subtotal.
  `serial_seconds` needs full coverage and no known context conflict. An empty comparable selection costs zero.
  `critical_path_seconds` and `scheduled_seconds` can be unknown even
  when a plan is complete. Signed savings compare before minus after.
- Scoped history v2 optionally records `context.plugins_sha256` as 64
  lowercase hex digits. Missing or null means unknown. A single history
  cannot mix scoped and unscoped rows, known and missing inventories or
  different known inventories. The merge command enforces the same rule.
- Estimates expose `compatibility.status` and `compatibility.fields` for
  `project`, `bst_version`, `options`, `strict` and `plugins_sha256`.
  Conflicts take precedence over unknowns. V1 and older v2 samples can
  support forecasts with `unknown` confidence. A scoped history still
  requires matching core fields. A plugin conflict retains historical
  measurements but withholds forecasts. Lint rejects conflicting timing
  comparisons and reports accepted decisions under `history_compatibility`.
- Optimization, timing and cache reports expose `compatibility` for the
  window. Optimization excludes incompatible timings from rankings and
  keeps key counts. The series records `baseline_context` and interval
  `context`. Each log pair records its own `context`. Cache run decisions
  cover the series so far. Timing run decisions cover the active forecast
  pool including any seed. A conflict starts a fresh pool at that run.
  Cache observations and actual job durations remain independent of
  forecast confidence.
- `bst-plan --actual` keeps the displayed outcome and adds per-element
  `successes` and `issues`. Read `actual.consistent` for the whole decision.
  A `key_mismatch` may refer to a success before the displayed job.
  Timing reports add `runs[].jobs`. Each success records its action,
  logged key and evidence (`full`, `prefix`, `ambiguous`, `missing`,
  `mismatch` or `name_only` for a plan without an expected key).
  Cache audit counts elements with multiple successes per run under
  `multiple_successes`. It retains each job for repeat analysis.
- `bst-plan --run` can have an observed path but no prediction or timeline.
  Read `missing_history`, `issues` and `timeline_unavailable`. Cache
  availability is a fraction from 0 to 1, or null without eligible entries.
  A prefix match and a full key match carry different evidence.
- Sizes are bytes. `known_file_bytes` can be zero when `file_bytes` is
  unknown. `read_sizes` requires complete runtime coverage, matching
  known counts, consistent totals and distinct elements. Its values
  remain `(kind, key, file_bytes)`. Pass the original mappings to `lint`
  to preserve the evidence. Plain mappings are treated as legacy data.
- `bst-du` v1 adds `elements[].measurement`. The row key is the graph
  claim. Sources `checkout`, `cas` and `export` carry the observed
  `element` and `key`. CAS also records the files `tree` digest.
  `archive` has a caller-supplied owner. `skipped` and `missing`
  distinguish non-artifact kinds from incomplete measurements.
  Reports without `measurement` are legacy v1.
- The [offline manifest](README.md#offline-size-evidence) is a separate
  JSON document with `format_version: 1`, `query: "size-export"` and
  an `artifacts` array. Each entry has the qualified `element`, full
  `key`, numeric sibling filename `archive` (e.g. `000000.tar`), lowercase
  `sha256` and positive tar byte length `size`. A verified `export`
  measurement retains those fields.
- `bst-lint` size metrics add `size_evidence.required` and `before` and
  `after` counts by source. Only `checkout`, `cas` and `export` with
  matching full keys satisfy `require-bound`. `skipped` is exempt.
  `legacy` and `unbound_*` are usable with the default policy.
  Invalid reports raise `ValueError` independently of `fail_on`.
- A null key cannot establish a key change. Simulation reports have no
  observed key evidence. A null YAML origin means the location is unknown.
  Missing paths use null for a singular path and an empty array for a list.
  In graph diffs a missing side is null. In closure changes the absent
  role set is an empty array.

Run `python3 -m pytest -q tests/tree/test_contracts.py` from `contrib/bst-tools`
after the [development install](README.md#development). Keep the installed
executables from that environment on PATH. The suite runs offline, including
the history-to-plan and size-to-lint pipelines. Inspection tests use a
controlled project inspector. Live BuildStream coverage runs separately in CI.

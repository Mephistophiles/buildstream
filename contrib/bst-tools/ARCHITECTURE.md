# Architecture review after P14

Reviewed on 2026-12-28 at [4e52461](https://github.com/Mephistophiles/buildstream/tree/4e524613094d612ee8e3859f2f59ad78fa7a9bff/contrib/bst-tree).
The [roadmap](roadmap.md) tracks proposed changes. The first correctness fix
is saved-plan validation. The largest gap in what we can explain is the step
between declaring an input and shipping bytes from it.

## P21 packaging update

The findings below describe the P14 baseline. The [current layout](docs/core.md#package-layout)
puts seven domains in one wheel and preserves `bst_tree.api` as a compatibility
module. Shared code lives in `bst_tools.core`. The [boundary tests](tests/core/test_boundaries.py)
check relative and absolute imports against the new source directories.

## What to preserve

| Boundary | Current responsibility | Invariant |
| --- | --- | --- |
| [Capture](src/bst_tools/tree/adapter.py) and [storage](src/bst_tools/tree/storage.py) | Live BuildStream queries, JSON, gzip and packed snapshots | Offline analysis can run without a project. A packed graph query can skip input history. |
| [Graph](src/bst_tools/tree/model.py) and [traversal](src/bst_tools/tree/traversal.py) | Declarations, target selection and role-aware paths | A build path takes one build edge followed by runtime edges. A dual declaration can participate in both roles. |
| [KeyGraph](src/bst_tools/tree/keygraph.py), [costs](src/bst_tools/tree/costs.py) and [planning](src/bst_tools/tree/plan.py) | Key inputs, cost propagation and scheduled tasks | Runtime components can be cyclic. A cost calculation that needs a topological order may reject cycles. A predicted job is distinct from a reachable element. |
| [Impact](src/bst_tools/tree/impact.py) and [optimization](src/bst_tools/tree/optimize.py) | Simulations and candidate edits | Preserve the original snapshot and YAML. State the target, role and assumptions behind each estimate. |
| [Public API](API.md), [command contracts](tests/tree/test_contracts.py) and the TUIs | Headless Python calls, versioned JSON and interactive views | Keep 24 standalone entry points, 22 JSON producers, API v1 and snapshot formats 1–3. Keep Textual optional. |

The [suite boundary](docs/core.md) matters for future work.
Keep graph reasoning here. Exchange versioned reports with ownership and ELF
tools. Share generic subprocess support through `bst-tools-core` and use the
optional CAS index for inventory. Keep the removed dispatcher out of this path.

## Findings

### A1. A successful comparison can produce invalid JSON · P15

[`saved_plan`](src/bst_tools/tree/plan_cli.py) checks action groups, membership and
completeness. `run` attaches `actual` to that same input document. Required
fields outside those checks can disappear from the output.
I replayed [the fixture log](tests/tree/contracts/build.log) against a generated
plan, changing one field at a time.

| Saved input | Exit with `--check` | `actual.consistent` | [Plan v1 schema](src/bst_tools/tree/report-schemas.json) |
| --- | --- | --- | --- |
| Original | 0 | true | Valid |
| Omit `targets` | 0 | true | Invalid |
| Omit `elements["app.bst"].state` | 0 | true | Invalid |
| Omit `elements["app.bst"].key` | 0 | true | Invalid |

The last case exercises documented name-only comparison for older plans.
Normalize that missing key to `null`. Reject malformed required structure
before comparison. Keep schema validation in contract tests so the base wheel
can stay lightweight.

Reproduce from `contrib/bst-tools` with the installed commands and test extra.
The last line raises a validation error on the reviewed revision.

```sh
cd tests/tree/contracts
python3 - <<'PY'
import json
import subprocess
import tempfile
from pathlib import Path
from jsonschema import Draft202012Validator
from bst_tree.api import report_schema

def plan(*args):
    return json.loads(subprocess.check_output(["bst-plan", *args, "--format", "json"]))

with tempfile.TemporaryDirectory() as tmp:
    path = Path(tmp) / "plan.json"
    saved = plan("--snapshot", "after.json")
    del saved["targets"]
    path.write_text(json.dumps(saved), encoding="utf-8")
    result = plan("--from-plan", str(path), "--actual", "build.log", "--check")
    Draft202012Validator(report_schema("bst-plan")).validate(result)
PY
```

### A2. Different consumers assume different build contexts · P15

With two copies of [after.json](tests/tree/contracts/after.json) differing only in
`metadata.options.arch` (`x86_64` and `aarch64`), `api.lint` with the default
policy and a baseline returned `failed=False`. [Trends](src/bst_tools/tree/trends.py)
rejected the same pair via `api.trends`. [Paired runs](src/bst_tools/tree/build_log.py) also require
strict snapshots and compare options and BuildStream version.
[History v1](src/bst_tools/tree/build_history.py) retains element names and timing
data only. Pooling two architectures can silently change the median.

Cross-configuration comparisons are useful. Give CI a shared, opt-in check
that distinguishes matching, conflicting and missing evidence. Keep historical
name-only samples identifiable. Record the actual artifact digest separately
from its predicted key and any log prefix.

### A3. The graph stops at declared inputs · P16–P18

[Build log events](src/bst_tools/tree/build_log.py) recognize scheduler outcomes.
[Input provenance](src/bst_tools/tree/provenance.py) explains configuration and YAML
origins. [Size reports](src/bst_tools/tree/size.py) count files in selected artifacts.
None of these establish which staged headers were read, which archive members
the linker selected or which files reached an integrated image.

[`Element._stage_artifact`](../../src/buildstream/element.py) has the staging
result, filters and overlap context. [`BuildElement`](../../src/buildstream/buildelement.py)
runs shell commands in batches. [`_SandboxREAPIBatch`](../../src/buildstream/sandbox/_sandboxreapi.py)
can combine several commands in one script. A hook on `Sandbox.run` alone
misses nested tools. A client can also submit a [remote action](../../src/buildstream/sandbox/_sandboxremote.py)
that returns a cached result. See the [trace design](BUILD_TRACE.md) for the
proposed experiment, evidence model and limits. No executor tracing was tested
as part of this review.

### A4. Two dependency cycles cross responsibilities · P19

The 48 package modules have 161 distinct direct relative import pairs at
module level and 179 including nested imports. The first graph is acyclic.
The second has two nontrivial strongly connected components.

| Cycle or coupling | Cause | Proposed cut |
| --- | --- | --- |
| `plan` ↔ `build_timing` | `plan.run` imports timing locally. Timing imports `plan` and `requirements`. | Put CLI selection and rendering above both analyses, following [impact_cli](src/bst_tools/tree/impact_cli.py). |
| `model` ↔ `provenance` | `Graph._from_dict` loads the v3 validator. The validator imports `same_value`. | Extract type-preserving JSON equality to a leaf module. Keep v3 validation mandatory on full loads. |
| `optimize` → `lint`, `impact` → `semantic` | Alternative paths and role constants live in feature modules. | Move shared graph primitives next to traversal. Keep policy and presentation with their respective callers. |

Counted `ast.ImportFrom` with a nonzero level in `src/bst_tools/tree/*.py`,
deduplicating source/destination pairs, resolving `from . import name`
and comparing `Module.body` with `ast.walk`. Importing `bst_tree.api` in
a fresh interpreter loaded 27 package submodules including the facade.
This measures coupling. It does not measure startup latency.

#### P19 follow-up

[Planning](src/bst_tools/tree/plan.py) computes the task graph and schedule.
[Timing](src/bst_tools/tree/build_timing.py) uses those calculations.
[The CLI](src/bst_tools/tree/plan_cli.py) selects live, saved or logged input,
calls the [saved-plan validator](src/bst_tools/tree/plan_validation.py) when
needed and delegates text output to [plan_render](src/bst_tools/tree/plan_render.py).
History collection also has a [separate entry point](src/bst_tools/tree/build_history_cli.py)
so that estimating durations does not import the CLI or project adapter.

The model calls the provenance validator on full v3 loads. Both provenance
and comparison code use [typed JSON equality](src/bst_tools/tree/json_values.py).
Choosing a live provenance executable belongs to the project adapter.
[Traversal](src/bst_tools/tree/traversal.py) owns alternative paths, roles and scopes.

The [import tests](tests/tree/test_imports.py) walk the Python syntax tree,
including local imports, and check the whole package for cycles. They also
check transitive dependencies of the analysis modules. The P18 tree had two
cycles across 64 modules. The P19 tree has none across 69 modules, counting
the package initializer. Dynamic imports by string are outside this check.

### A5. Repeated graph work in review and optimization · P20

Constructing [ReviewApp](src/bst_tools/tree/review_tui.py) with two copies of
`after.json` and changing the new `lib.bst` and `app.bst` keys to 64 `d`
and 64 `e` characters respectively invoked `KeyGraph.__init__` four times.
[SemanticDiff](src/bst_tools/tree/semantic.py) builds two indexes without consumers.
[Key explanation](src/bst_tools/tree/explain.py) builds two with consumers for
this strict pair. [Switching pairs](src/bst_tools/tree/review_cache.py) uses the
same combination. The [combined benchmark](benchmarks/graphs.py) hosts a
semantic screen in isolation. It misses this construction cost.

For each row below, replace the fixture dependencies with N leaves copied
from `lib.bst`, each with a single incoming build edge from `app.bst`.
Clear `cache_state` and count `Graph.adjacency` calls during
`api.optimize(graph, suggest_build="app.bst", limit=...)`.

| Direct build inputs | `limit=10` | `limit=None` |
| ---: | ---: | ---: |
| 100 | 35 | 305 |
| 500 | 35 | 1,505 |
| 1,000 | 35 | 3,005 |

Each call allocates lists and sorts edges. The counts describe this graph
shape only. Each simulation changes the graph, so a global cache would risk
stale answers. Share immutable indexes within a comparison and use a separate
view for each edit. Keep full replay as a correctness oracle. Profile
`size_report` separately on chains, where it computes closure per element.

**P20 follow-up.** Review now shares one key index per side of a strict
comparison. For build suggestions two passes label dependencies reached
exclusively through one direct build input, first for staging and then
for all selected targets. Timed and explained queries overlay the affected
row. The batch still gets a complete simulation. See the [measurements](benchmarks/README.md#review-suggestions-and-size)
and [regression tests](tests/tree/test_resources.py).

### A6. Snapshot reads have no shared byte budget · P20

[`load_data` and `_unpack`](src/bst_tools/tree/storage.py) validate formats and
section names. JSON and gzip decode complete documents. Packed reads can
load whole sections, read arbitrarily long provenance records and spool
non-seekable input to disk. Live subprocess limits do not bound these
operations. Add explicit budgets and cleanup tests before reusing this
path for large evidence files. Keep trace records independently streamable.

**P20 follow-up.** [Snapshot read limits](README.md#snapshot-read-limits)
now cover expanded JSON, the sum of selected ZIP members, individual
provenance records and temporary disk usage for packed streams. The reader
closes the spool on errors and cancellation. Trace replay keeps its separate
stream and record limits.

# Find an intact image inside other archives

Start with a [portable release](releases.md). Give `bst-sbom` the output ID
from the manifest. Both directions work on the base wheel without source trees,
BuildStream, network access or the original archives. Use the optional
[local index](sbom-index.md) to reuse inventory evidence between queries.

- `--containers-of image1` starts with image1 and finds every enclosing archive.
- `--contents-of image3` starts with image3 and follows embedded archives inward.
- `--to-output ID` restricts either query to paths ending at the specified bytes.
  Without it the result includes intermediate witnesses in increasing hop count.

A hop requires a **regular file** with the exact transport SHA-256 and byte
length of the child archive. Every occurrence has a separate path. A symlink,
hardlink, loose file from the inner image, equal extracted inventory or declared
import cannot establish a hop. Multiple producers of the same bytes remain
candidates. A match establishes containment regardless of who made the copy.

## Try both directions

Run the [three-image exercise](sbom.md#three-image-exercise) first to create
the tar files. This example uses illustrative producer records. It also makes
a second bundle that deliberately lacks the intermediate output.

```sh
python3 - <<'PY'
import json
from pathlib import Path

def spec(name, outputs):
    builds = [
        dict(id="job-" + item, repository="example/" + item, revision=None,
             source=".", source_state="unknown", producer="demo", run="run-1",
             attempt=1, architecture="arm64", configuration="release")
        for item in outputs
    ]
    rows = [dict(id=item, build="job-" + item, slot="rootfs") for item in outputs]
    Path(name).write_text(json.dumps(dict(format_version=1, release="r1",
                                         builds=builds, outputs=rows)))

spec("all.json", ["image1", "image2", "image3", "repacked"])
spec("outer.json", ["image1", "image3"])
PY

bst-sbom --export-release all.json images \
  --artifact image1 image1.tar --artifact image2 image2.tar \
  --artifact image3 image3.tar --artifact repacked repacked.tar
bst-sbom --containment images --containers-of image1
bst-sbom --containment images --contents-of image3 --to-output image1 --json > inward.json
```

The first query shows the direct copy at `/vendor/base.tar` in image2 and
the two-hop path through image2 into image3 at `/recovery/sdk.tar`.
The inward query visits these paths in reverse order. The loose copy at
`/opt/codec.dat` remains visible in ordinary `--report` file searches.
The repacked output appears in `same_inventory` and contributes no hop.

## Inspect a missing intermediate

```sh
bst-sbom --export-release outer.json partial \
  --artifact image1 image1.tar --artifact image3 image3.tar
bst-sbom --containment partial --containers-of image1 --to-output image3
bst-sbom --containment partial --containers-of image1 --to-output image3 \
  --scan-nested --artifact image3 image3.tar --json > recovered.json
python3 - <<'PY'
import json
from pathlib import Path

def first_route(file):
    report = json.loads(Path(file).read_text())
    assert report["result"] == "found"
    return [hop["path"] for hop in report["paths"][0]["hops"]]

assert first_route("inward.json") == ["/recovery/sdk.tar", "/vendor/base.tar"]
assert first_route("recovered.json") == ["/vendor/base.tar", "/recovery/sdk.tar"]
PY
```

The first search stops at an opaque archive boundary. The second verifies
the supplied image3 bytes and inspects the nested tar. This recovers the
byte path. The anonymous intermediate has no producer record. Repeat
`--artifact OUTPUT TAR` for additional roots. All roots share one budget.
Only explicit local files are opened. Members are inspected in memory.
No extraction, execution, host link traversal or content fetching occurs.

## Read the evidence

`--json` returns `sbom-containment` v1 under the
[`bst-sbom` schema](../API.md). Pin the manifest with
`--expect-manifest SHA256` when you have its digest from a trusted source.

| Field | Interpretation |
| --- | --- |
| `manifest_sha256`, `release`, `producers` | Input scope and declared build, repository, revision, architecture and slot by output ID. Provenance remains manual |
| `nodes` | Keyed by `sha256:size` of archive bytes. Each node lists all candidate output IDs, inventory identity, native report reference and evidence source |
| `paths[].hops[]` | Parent and child keys always describe physical containment. Hop order follows the query direction. Each path is local to one parent |
| `evidence` | For `report`, SHA-256 of the native JSON and zero-based `files` index. For `scan`, SHA-256 of the parent transport and zero-based tar header index including directories and links |
| `paths[].stop` | Target reached, intermediate prefix, leaf, no known parent, partial branch or depth limit |
| `coverage` | Aggregate work, gaps with the node and member path where known, and count of further omitted diagnostics |

A valid query exits 0. Check `result` **and** `coverage.complete` in CI.
`found` can coexist with gaps. An empty partial search returns `unknown`.
Only a complete empty search returns `no-match-in-scope`. Scope is the
supplied release and the supported archive candidates examined. Unrelated
gaps in that release can also make coverage partial. Missing report files
are reported as gaps during traversal. Strict `--validate-release` still
rejects them. Corrupt reports, stale archive bindings, unknown IDs and
invalid options exit 2.

## Limits and supported streams

| Option | Default | Scope |
| --- | --- | --- |
| `--max-depth` | 16 | Hops from each supplied root and from the query start, at most 64 |
| `--max-expanded-bytes` | 128 MiB | Root archive bytes, nested streams charged again at descent and each gzip expansion |
| `--max-entries` | 100000 | Inventory entries and scanned headers combined |
| `--max-paths` | 100 | Returned paths, breadth-first frontier width, extra nested streams queued and detailed stops, each at most 1000 |
| `--timeout` | 30 seconds | Cooperative deadline checked during graph work, scanning and traversal. Blocking I/O and mandatory release checks may take longer |

Report-only lookup compares all regular members regardless of extension.
Common archive suffixes flag unexamined boundaries. Scanning additionally
recognizes tar and compression signatures. It supports ordinary regular
files, directories and links in plain or single-stream gzip tar. It skips
links. Unsupported formats or extensions such as PAX and GNU sparse
headers, ambiguous names, cycles, invalid headers, truncated streams and
exhausted limits leave explicit gaps. A rejected stream contributes no
partial member list. Unrecognized formats with no identifying name or
signature are outside the search scope.

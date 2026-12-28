# SBOM across images and repositories

A software bill of materials (SBOM) describes what a particular deliverable
contains. To answer **which products ship a change from a given repository**,
keep the inventory and the evidence of how it got there. A source dependency,
a build input and an installed file can be three different things.

[What works today](#what-works-today) · [Three-image exercise](#three-image-exercise) ·
[Proposed tracking model](#proposed-tracking-model) · [Delivery plan](../roadmap.md#next-stages)

## What works today

Start with the actual released tar, ideally retained by release CI. A fresh
`bst artifact checkout --deps none --no-integrate --tar image1.tar image1.bst`
can inventory an artifact. Packaging, integration, overlays and signing
after checkout can change what users receive. Label the stage you captured.

| Question | Command or input | What it establishes |
| --- | --- | --- |
| Why is a dependency reachable? | `bst-why image1.bst codec.bst --snapshot graph.json` | Declared dependency paths and roles in one snapshot |
| Who provided a path? | `bst-blame --cas /usr/lib/libcodec.so image1.bst` | Candidate local artifact owners, including overlaps |
| What did the build access? | `bst-usage run.jsonl --consumer player.bst --file /usr/lib/libcodec.a` | Staging and observed operations for a build attempt |
| Which static members contributed? | `bst-sbom --image image1.tar --link player player.map --archive /usr/lib/libcodec.a libcodec.a --json` | Map evidence bound to supplied inputs. Preserve matching outputs, maps and transforms. |
| Which roots require a shared library? | `bst-sbom --image image1.tar --analyze-elf --needed libcodec.so.1` | Modeled resolution per ELF root and loader profile, including failures |
| Which images have these bytes or a link witness? | `bst-sbom --report base base.json --report sdk sdk.json --provider "$sha"` | Independent matches and possible paths in the named inventories |
| Which images enclose this output? | [Archive containment](containment.md) with `bst-sbom --containment images --containers-of image1` | Direct and transitive paths supported by exact archive bytes |
| Which builds published the same archive? | [Portable release manifests](releases.md) and `bst-sbom --validate-release published --json` | Compare transport digests while preserving distinct producers |
| Which repository imported that particular release? | Release record plus a consumer's resolved input record | Requires evidence outside the current image report |

Save native reports **before** querying. The following commands use the ELF extra.

```sh
bst-sbom --image image1.tar --analyze-elf --json > base.json
bst-sbom --image image2.tar --analyze-elf --json > sdk.json
bst-sbom --report base base.json --report sdk sdk.json --needed libcodec.so.1 --json
```

Use `--file /path` to explain a shipped path. Use `--provider` with a file
or static archive SHA-256 to walk forward. Inspect the actual edges. A
digest can match a file directly or reach a consumer through link, transform
and ELF evidence. A zero exit code alone says nothing about the number of hits.
Read `images[].matches`, `possible` and `coverage`, including unaudited roots.
Keep the original reports. A search result is a view over them.

**Two meanings of archive.** `--image` takes a shipping tar. In `bst-sbom`,
`--archive` binds an **ar** library to its exact path in a linker map.
For nested tar files use the byte comparisons below. For nested static
libraries, preserve the original ar files, member identifiers, link map,
LTO resolution data and any subsequent strip/objcopy steps. Thin archives
need separately retained inputs. The current reader rejects them.

[Link evidence and ambiguity](../README.md#following-libraries-into-an-image)
explains the limitations of discarded sections, inlining and linker scripts.
[SPDX export](../README.md#exporting-spdx-and-checking-image-regressions)
is a useful interchange view of files and resolved dependencies. Retain
native evidence and the release records for cross-repository investigations.

## Three-image exercise

Suppose `platform/base` publishes image1. `sdk/bundle` places that tar in
image2. `product/device` places image2 inside image3 and also installs a loose
file with the same bytes as a file from image1. Can we distinguish the two
routes? The following runs offline with the base wheel in a new empty directory,
Python 3 and `sha256sum`. The repository names are illustrative.

```sh
python3 - <<'PY'
import io
import tarfile
from pathlib import Path

def pack(name, members, mtime=0):
    with tarfile.open(name + ".tar", "w") as archive:
        for path, data in members.items():
            entry = tarfile.TarInfo(path)
            entry.size = len(data)
            entry.mtime = mtime
            archive.addfile(entry, io.BytesIO(data))

payload = b"codec-v1\n"
pack("image1", {"usr/share/codec.dat": payload})
pack("image2", {"vendor/base.tar": Path("image1.tar").read_bytes()})
pack("image3", {"recovery/sdk.tar": Path("image2.tar").read_bytes(),
                "opt/codec.dat": payload})
pack("repacked", {"usr/share/codec.dat": payload}, mtime=1)
PY

for name in image1 image2 image3 repacked
do
    bst-sbom --image "$name.tar" --json > "$name.json" || exit 1
done

search_images() {
    bst-sbom --report image1 image1.json --report image2 image2.json \
             --report image3 image3.json --provider "$1" --json
}

payload=$(python3 -c 'import json; print(json.load(open("image1.json"))["files"][0]["sha256"])')
search_images "$payload" > payload.json
search_images "$(sha256sum image1.tar | cut -d' ' -f1)" > base.json
search_images "$(sha256sum image2.tar | cut -d' ' -f1)" > sdk.json

python3 - <<'PY'
import json
from pathlib import Path

def read(name):
    return json.loads(Path(name + ".json").read_text())

for name in ("payload", "base", "sdk"):
    print(name, {row["name"]: [item["path"] for item in row["matches"]]
                 for row in read(name)["images"]})
assert read("image1")["inventory_sha256"] == read("repacked")["inventory_sha256"]
assert Path("image1.tar").read_bytes() != Path("repacked.tar").read_bytes()
PY
```

These are the direct matches for the three fixtures.

| Query | image1 | image2 | image3 |
| --- | --- | --- | --- |
| File bytes | `/usr/share/codec.dat` | — | `/opt/codec.dat` |
| Exact image1 tar bytes | — | `/vendor/base.tar` | — |
| Exact image2 tar bytes | — | — | `/recovery/sdk.tar` |

Each dash is **no direct match at this level**. The two archive matches
establish a nested byte path from image1 through image2 into image3. The
loose payload in image3 could come from a different copy. Matching bytes
alone cannot identify who produced it. Neither route establishes that the
device runs the enclosed software.

Continue with [archive containment](containment.md#try-both-directions)
to find this chain in either direction and inspect a missing intermediate.
For an independent check, run this explicit join in the same directory.
It compares regular file bytes and lengths at each hop.

```sh
python3 - <<'PY'
import hashlib
import json
from pathlib import Path

for child, parent in (("image1", "image2"), ("image2", "image3")):
    data = Path(child + ".tar").read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    rows = json.loads(Path(parent + ".json").read_text())["files"]
    paths = [r["path"] for r in rows if r["type"] == "file"
             and r["size"] == len(data) and r["sha256"] == digest]
    if not paths:
        raise SystemExit(f"No exact embedded copy of {child} in {parent}")
    print(child, "inside", parent, paths)
PY
```

The example reads tiny files into memory. Stream production digests. A
repacked tar here differs only in timestamp. It has a different transport
digest and the same `inventory_sha256`. That inventory excludes directories,
timestamps, ordering and optional evidence. Treat normalized equivalence
as a separate observation. When a downstream build unpacks, moves or filters
files, recover the copy or packaging record. Equal layouts cannot identify
the assembly operation.

## Release tracking model

[Release manifests](releases.md) preserve producer records, file and tar
identities, and explicit input checks. [Archive queries](containment.md)
follow intact tar files within a release. [Release scopes](release-scope.md)
connect those queries across explicitly collected repositories. [Packaging manifests](assembly.md)
record file-level transitions across unpacked layouts and linked outputs.

### What each producer should keep

Keep one immutable record per output, alongside the build's native data.
Do this at publish time in each repository, including repositories without
BuildStream. A downstream repository also records its **resolved inputs**.
Collect records from a named set of participating repositories for a release.
An offline directory of records is enough for the first implementation.

| Record | Minimum evidence |
| --- | --- |
| Source revision | Stable repository ID, full commit, subdirectory, clean/dirty/unknown, resolved submodule or junction revision when applicable |
| Build | Producer ID, run and attempt, target platform and configuration identity, tool versions, qualified element and full key if present, snapshot reference |
| Output | Output slot, exact transport digest and length, media type, optional CAS files-tree digest, native inventory digest, report digest and version |
| Input | Consumer run, dependency declaration location, selected upstream repository and release, expected digest, verified downloaded digest and length, resolved revision if available |
| Assembly | Exact inputs and output of a packaging action, destination, path mapping, exclusions, overlay order, replacements and transformations |
| Evidence | Originating record digest and location within it, observation type, collection limits, missing inputs and trust source |

Use immutable build and output IDs even for two producers of identical
bytes. Keep release tags, branch names and friendly image names as lookup
labels. Record the repository hosting a dependency declaration separately
from the repository publishing the resolved artifact. Strip credentials,
raw command lines and private environment values. For local changes, record
a reproducible source manifest digest or mark source identity unknown.

### Reading an answer

Starting at `platform/base@revision-A`, read both matches and gaps.
The following illustrates possible conclusions across a release scope.

| Consumer | Evidence | Conclusion |
| --- | --- | --- |
| `sdk/bundle@B` | Resolved input points to A, verified tar digest, exact file in image2 | Imports A and embeds its bytes at `/vendor/base.tar` |
| `product/device@C` | Resolved input points to B, verified image2 inside image3 | Ships A transitively under `/recovery/sdk.tar` then `/vendor/base.tar` |
| `product/device@C` loose file | Equal payload digest, no copy record | Same bytes in `/opt/codec.dat`, origin unresolved |
| `qa/tests@D` | Trace observed a read from A, no retained final inventory | Build use observed, delivery unknown |
| `product/other@E` | Manifest names a moving tag, download record missing | Declared reference, exact revision unknown |
| Unreported repository in the release list | No record submitted | Missing coverage |

Only the byte comparisons in the exercise were measured. The resolved
input records in this table are additional hypothetical evidence. Without
them, even an exact embedded copy identifies bytes and possible producers.

Keep separate queries for **declared**, **used to build**, **contained in
the shipment**, and **required by a loader**. A build tool can run without
shipping. An unopened nested image can ship. An ELF dependency can be
unresolved. Never turn a sequence of different relations into a stronger
claim than the individual steps support.

### Joining static analysis and traces

The [assembly exercise](assembly.md) follows an archive member through a
real link, strip and two copies. A scoped plan provides the action-to-output
mapping when correlating a file-access journal.

1. Index final contents and retained archives by typed digest. Match intact
   embedded outputs first. If an inner report is missing, show the exact
   boundary where inspection stopped. A nested path uses one path per layer.
2. For exploded layouts, replay a recorded copy plan or layer manifest.
   Check source and final digests at each destination. Preserve overwritten
   entries as build history. Only the final surviving entry counts as shipped.
   Without that plan, show content overlap and competing sources as candidates.
3. Match trace attempts using the same build, qualified element, full key and
   staged provider. A matching read supports use during that attempt. A cache
   hit, lost events or a remote action leave observation gaps. Trace v1 has
   no general input-to-output copy mapping. Separate package records or new
   instrumentation are required to bind an operation to the final output.
4. For static linking, follow archive member and map evidence into the linked
   output, then any validated transforms and final file. For dynamic linking,
   keep the ELF root, inherited search paths and loader profile inside one
   image. Do not satisfy a missing library with a file from a sibling image.
5. Walk in either direction with bounded depth, result count and cycle
   detection. Return each hop's release, path, evidence reference and gaps.
   Maintain both independent producers if a digest has multiple origins.
   An unknown hop stays unknown through downstream traversal.

A repository inventory needs a declared scope, such as a release manifest
listing repository revisions and expected outputs. Report how many were
expected, imported, stale, rejected or absent. A negative answer only
applies to the inspected scope and relation. CI can compare two releases
without mistaking the loss of a report for the removal of a dependency.

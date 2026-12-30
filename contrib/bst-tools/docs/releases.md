# Portable release manifests

Use `bst-sbom` in release CI to preserve **who published which bytes**.
Each output gets its own ID even when two builds publish the same file.
The base wheel works offline. Export scans tar files without extracting them.
Validation needs only the portable directory unless you supply additional files.

## Publish two outputs

This example uses `image1.tar` and `image2.tar` from the
[three-image exercise](sbom.md#three-image-exercise). The build IDs, keys
and revisions below are illustrative. In CI supply full resolved values.
Run the example in a directory without an existing `published` entry.

```sh
python3 - <<'PY'
from pathlib import Path
import hashlib, json

base = Path("image1.tar").read_bytes()
spec = {
    "format_version": 1, "release": "sdk-42",
    "builds": [
        {"id": "job1", "repository": "platform/base", "revision": "a" * 40,
         "source": ".", "source_state": "clean", "producer": "buildstream",
         "architecture": "aarch64", "configuration": "release", "run": "ci-107", "attempt": 1},
        {"id": "job2", "repository": "sdk/bundle", "revision": "b" * 40,
         "source": "packaging", "source_state": "clean", "producer": "make",
         "architecture": "aarch64", "configuration": "release", "run": "ci-78", "attempt": 2},
    ],
    "outputs": [
        {"id": "base", "build": "job1", "slot": "rootfs",
         "element": "images/base.bst", "key": "c" * 64},
        {"id": "sdk", "build": "job2", "slot": "bundle"},
    ],
    "inputs": [
        {"id": "vendor-base", "build": "job2", "declaration": "vendor/manifest.json",
         "repository": "platform/base", "revision": "a" * 40, "release": "base-12",
         "expected": {"sha256": hashlib.sha256(base).hexdigest(), "size": len(base)}},
    ],
}
Path("producer.json").write_text(json.dumps(spec))
PY

bst-sbom --image image1.tar --json > analysis.json
bst-sbom --export-release producer.json published \
  --artifact base image1.tar --artifact sdk image2.tar \
  --verify-input vendor-base image1.tar --attach-report base analysis.json
```

Supply one `--artifact OUTPUT TAR` for every output. Local filenames come
only from explicit arguments. The example computes the expected identity
from a known fixture. In production take it from an independently pinned
upstream record and verify the actual input file received by the build.

## Verify at the receiving end

```sh
bst-sbom --validate-release published --json > checked.json
cmp checked.json published/manifest.json
report=$(python3 -c 'import json; print(json.load(open("checked.json"))["outputs"][0]["report"]["sha256"])')
bst-sbom --report base "published/$report.json" --file /usr/share/codec.dat
```

For integrity across machines, retain the printed manifest SHA-256 in
trusted release metadata. Supply it with `--expect-manifest SHA256`.
The adjacent checksum detects corruption. Anyone who can replace the
directory can replace that checksum too. There is no signature or automatic
repository authentication. `provenance: "manual"` labels producer claims,
including CAS, snapshot and source identities.

Validation checks every bundled report, its exact length and digest,
its binding to the recorded transport, and its recomputed inventory.
Repeat the relevant binding flags to recheck external files. With
`--artifact` the validator rescans the archive. With `--attach-report`
it checks the original report bytes, including whitespace. Without those
files the check covers only the bundle. Exit 0 means the supplied checks
passed. Bad inputs, stale bindings and invalid directories exit 2.
A failed export leaves the destination unpublished. Choose a new directory
for each release. The exporter validates a private sibling directory before
renaming it into place.

To [find nested archives](containment.md) in this example, run
`bst-sbom --containment published --containers-of base`. The SDK encloses
the base archive at `/vendor/base.tar`.

## Record rules

- IDs are unique across builds, inputs and outputs in a manifest. Every
  build must have an output. A build may publish multiple slots per element.
  Keep separate build IDs for different architectures, configurations and
  attempts. External references should pin the manifest digest and record ID.
- Use public identifiers of 1–128 ASCII letters, digits, underscores,
  dots, pluses or hyphens starting with an alphanumeric or underscore.
  Repository IDs, source directories and input declaration paths use these
  components separated by slashes, up to 512 characters. Use `.` for the
  source root. Keep credentials, command lines and environment variables
  out of identifiers. Review public filenames and link targets before sharing.
- Use a full lowercase 40- or 64-hex revision or `null` if unknown.
  `source_state` is `clean`, `dirty` or `unknown`. For local changes,
  supply `source_manifest_sha256` for a reproducible manifest or treat
  exact source identity as unknown. Optional `snapshot` takes SHA-256
  and size of the saved snapshot bytes. Optional `tools` is a list of
  objects with public `name` and `version` identifiers.
- For `producer: "buildstream"`, include the qualified element and full
  64-hex cache key. Other producers can omit the pair. Record an optional
  `cas_tree` using SHA-256 and size of the serialized CAS files-root
  Directory object. A CAS reference alone cannot reproduce a shipping tar.
- Each optional input records the consuming build and its declaration
  separately from the upstream repository, revision and release. A matching
  file at export adds `observed` and status `matched`. An unchecked import
  stays `unverified`. Later validation preserves that publication status.
  Matching bytes alone cannot identify which repository supplied them or
  whether the packaging action used them.

## Record inputs and build use

For [cross-repository search](release-scope.md), add optional `kind`
(`junction`, `vcs`, `archive` or `vendor`), declaration `line` and `ref`
label to an input. Record the full resolved `revision` even when retaining
a tag. A null revision leaves the input unresolved. Pin the upstream
`output`, `manifest_sha256`, `architecture` and `configuration` when known.
CI supplies these records explicitly.

To preserve a positive build observation, add a `staged` object to the
input. Its `output` is the local consuming output ID. Set `provider`,
`artifact` and absolute sandbox `path` from the staging record. Supply
`--verify-input dep received.tar --input-trace dep build.jsonl` during
export. The consumer must have an element and full key. The journal must
match its run and successful attempt with zero dropped events. Only a
matching read, pread64 or execve qualifies. An open alone is insufficient.

If the output declares `cas_tree` and the successful attempt records a
files-tree digest, both SHA-256 and byte length must match. Export and
revalidation with `--input-trace` reject a conflict with
`output-tree-mismatch`. A legacy journal without a digest can still
document a positive event. The v1 `use` record alone cannot prove the
output tree. [Assembly replay](assembly.md#supply-private-evidence)
requires that digest when checking an action against a declared tree.

Keep the original journal private. The published `use` contains its digest
and length, operation and action number. Repeat `--input-trace` with
`--validate-release` to recheck it. The staging association remains a manual
claim. The trace cannot establish the origin of staged bytes by itself.

## Shared input journals

When several inputs use one journal, repeat the binding with each input ID.
For example, recheck two published observations with one replay.

```sh
bst-sbom --validate-release published \
  --input-trace headers build.jsonl --input-trace generator build.jsonl
```

Export, validation and assembly each read a regular file once per operation.
Hard links share that read. Separate files are checked independently even
when they have the same run ID. The reader checks the file identity around
the read and replay, computes the digest from the bytes read and rejects
a detected change. A later invocation opens the file again. A release
comparison does this independently on each side.

Each input still needs its own matching attempt, consumer key, staged path,
provider and artifact. Publication keeps the first matching execution if
present, otherwise the first read or pread64. Assembly checks a specified
action and requires a read or pread64 there. Ownership is determined at
the time of observation. A later overlapping stage leaves an earlier
unique read intact. An ambiguous observation cannot establish a read.

The limits apply separately to each operation or comparison side.

| Resource | Limit and accounting |
| --- | --- |
| Journal bytes | 64 MiB per file, charged once per distinct file against the shared 256 MiB document budget |
| Trace bindings | 100,000 input IDs, including references to the same file |
| Journal work | 1,000,000 units across all journals. Each attempt, action and input event costs one unit. Checking a binding costs up to two more units for publication or validation, or three per assembly source. |

Exhausting a journal limit fails the operation. The lookup is private,
in memory and discarded after use. Neither the published bundle nor the
[SQLite index](sbom-index.md) stores raw journals or the lookup.

## Byte identities in version 1

| Field | Bytes covered |
| --- | --- |
| `transport` | Entire supplied archive file, including compression, tar headers, timestamps, padding and trailing bytes |
| `inventory_sha256` | SHA-256 over native non-directory file records ordered by path, one compact JSON object plus LF per record, excluding `owner`, `metadata` and `sha1` |
| `files[].sha256` and `size` in the native report | Unpacked file payload, with hardlinks referring to their target payload. Symlinks retain their link text |
| `report` | Exact bytes of the generated native inventory v1 including its `transport` field. Identical reports share one `<sha256>.json` file |
| Optional `attachment` | Exact external native JSON bytes, validated at export. Only the reference travels. `inventory-only` leaves the original tar identity unknown. `declared-transport` also checks the report's stated transport against the scanned archive |
| `manifest.sha256` | Lowercase SHA-256 of the entire `manifest.json`, followed by LF |

All byte references use lowercase SHA-256 and byte count. Canonical records
use Python JSON with sorted keys, ASCII escaping, compact separators and
one trailing LF. `--json` writes the manifest itself. Its query is
`sbom-release`, covered by `bst_tree.api.report_schema("bst-sbom")`.
The bundled inventories remain searchable via `--report`. The catalog
contains no archive payloads, loader profiles, trace logs or private link
analysis. Retain external evidence separately for those queries.

JSON documents are limited to 64 MiB each and 256 MiB per batch. These
limits do not cap archive bytes or decompression. Bundle filenames are
fixed or derived from validated digests. Extra entries, symlinks, missing
reports, duplicate keys and unknown public fields are rejected.

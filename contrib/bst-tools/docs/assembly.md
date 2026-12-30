# Follow a packaged file or linked archive member

Use `bst-sbom --release-scope scope.json --assembly plan.json` when packaging
unpacks an input, changes paths, links a library or strips a binary. Keep
the plan with the [pinned scope](release-scope.md). It contains manual
packaging records. The search checks those records against verified imports,
regular files in the published inventories and any required external evidence.

## Try a real link and two products

Run the following in an empty directory on x86-64 Linux with GCC, GNU
binutils, tar, Python and the base wheel. This fixture publishes all four
outputs together. Separate release directories work with the same commands
and their own bundle aliases. The placeholder revisions are for this demo.

```sh
set -e
echo 'int decode(void) { return 42; }' > decode.c
echo 'int unused(void) { return 0; }' > unused.c
echo 'extern int decode(void); int media(void) { return decode(); }' > media.c
gcc -g -fPIC -c decode.c unused.c media.c
ar rcs libcodec.a decode.o unused.o
ld -shared -Map=media.map -o linked.so media.o libcodec.a
strip -o libmedia.so linked.so
tar cf codec.tar libcodec.a
tar cf media.tar libmedia.so
mkdir -p player/lib recorder/plugins
cp libmedia.so player/lib/audio.so
cp libmedia.so recorder/plugins/codec.so
tar cf player.tar -C player lib
tar cf recorder.tar -C recorder plugins

bst-sbom --image media.tar --archive libcodec.a libcodec.a \
  --link linked.so media.map --transform strip linked.so libmedia.so \
  --json > analysis.json

python3 - <<'PY'
from pathlib import Path
import hashlib, json, subprocess

def stamp(name):
    data = Path(name).read_bytes()
    return dict(sha256=hashlib.sha256(data).hexdigest(), size=len(data))

def save(name, data):
    Path(name).write_text(json.dumps(data))

spec = dict(format_version=1, release="demo", builds=[], outputs=[], inputs=[])
args = ["bst-sbom", "--export-release", "jobs.json", "published",
        "--attach-report", "media", "analysis.json"]
steps = []
revisions = {}
for n, (name, parent, target) in enumerate([
    ("codec", None, None), ("media", "codec", "/libmedia.so"),
    ("player", "media", "/lib/audio.so"), ("recorder", "media", "/plugins/codec.so"),
], 1):
    job = name + "-job"
    revisions[name] = str(n) * 40
    spec["builds"].append(dict(id=job, repository=name, revision=revisions[name],
        producer="make", source=".", source_state="clean", architecture="x86_64",
        configuration="release", run="demo", attempt=1))
    spec["outputs"].append(dict(id=name, build=job, slot="image"))
    args.extend(["--artifact", name, name + ".tar"])
    if not parent:
        continue
    dep = name + "-input"
    tar = parent + ".tar"
    spec["inputs"].append(dict(id=dep, build=job, declaration="Makefile",
        repository=parent, revision=revisions[parent], output=parent,
        release="demo", expected=stamp(tar)))
    args.extend(["--verify-input", dep, tar])
    file = "libcodec.a" if parent == "codec" else "libmedia.so"
    source = dict(input="demo:" + dep, path="/" + file, **stamp(file))
    step = dict(output="demo:" + name, operation="copy", sources=[source],
                destination=dict(path=target, **stamp("libmedia.so")))
    if parent == "codec":
        source["archive"] = file
        step.update(operation="link", linked_sha256=stamp("linked.so")["sha256"])
    steps.append(step)

save("jobs.json", spec)
subprocess.run(args, check=True)
with open("scope.json", "wb") as stream:
    subprocess.run(["bst-sbom", "--make-scope", "--bundle", "demo", "published"],
                   stdout=stream, check=True)
save("plan.json", dict(format_version=1, scope_sha256=stamp("scope.json")["sha256"],
                       steps=steps))
PY

search_plan() {
    bst-sbom --release-scope scope.json --bundle demo published \
      --assembly plan.json --attach-report demo:media analysis.json "$@"
}
search_plan --output demo:codec --source-path /libcodec.a --member decode.o
search_plan --output demo:player --destination /lib/audio.so
search_plan --output demo:codec --member unused.o --json > unused.json
```

The first query reaches the stripped library and both products. The reverse
query follows the rename back to the library and its archive. The unused
member contributes no route. In CI obtain the expected input identities
from trusted producer records and run `--verify-input` on the downloads.

## Record writes in packaging order

The plan is a version 1 JSON object with `scope_sha256` over the exact
scope file and a nonempty `steps` array. Each step specifies a scoped
`output`, an `operation` and a list of `sources`. A source names the
consuming build's scoped `input`, its original full path inside the upstream
image, SHA-256 and byte count. Each destination has `path`, `sha256` and
`size`. Use canonical absolute image paths. No path inside a plan opens a
host file.

| Operation | Record |
| --- | --- |
| `copy` | One source and an identical byte identity at the destination. Different paths record a rename. |
| `exclude` | One omitted source with no destination. It leaves earlier writes intact. |
| `link` | One or more archive sources, each with the exact map spelling in `archive`. Supply `linked_sha256` for the original linked output and a destination for the shipped bytes. |
| `transform` | One input binary and its transformed destination, with a strip or objcopy chain in the consumer's native report. |

For overlays, list successive writes to the same output and destination.
The last write wins even when its evidence is incomplete. A failed check
leaves a gap and cannot restore an earlier writer. Searches only cross
steps when the intermediate output **and file path** agree. The plan
covers explicitly recorded operations on regular files. Equal content,
an executable invocation or opening a file cannot establish a copy.

## Supply private evidence

- For a link or transform, bind the native report with `--attach-report OUTPUT FILE`
  during publication and pass that exact file with `--attach-report ALIAS:OUTPUT FILE`
  during replay. Matching map sections, emitted LTO symbols and corroborating
  linker script inputs refer to the original report. Ambiguous members and
  transforms cannot establish a route. Resolved ELF requirements are shown
  in their own image and loader root. They do not create delivery edges.
- To require an observed read, add the positive action number as `action`
  to a source. Record [staging metadata](releases.md#record-inputs-and-build-use)
  and pass `--input-trace ALIAS:INPUT JOURNAL`. The staged path must match
  the input path or the link archive spelling. Replay checks the run,
  successful attempt, consumer element and full key, optional CAS files
  tree, action and unique owner. When the output declares a tree,
  `output-tree-missing` means the journal lacks its digest and
  `output-tree-mismatch` means the hash or length disagrees. Both leave
  the delivery unconfirmed. Only a local read or pread64 counts.
  Multiple input IDs may share one [journal](releases.md#shared-input-journals).
  Each source is checked independently. A missing action yields
  `unknown-action`, an ambiguous file observation yields `ambiguous-owner`
  and a matching owner without a read yields `no-read`.
  Trace v1 has no output-write event. The plan explicitly ties the action
  to the output. Cache hits, failed attempts, remote execution and event
  loss leave gaps. No worker changes are required.
- Compare the observed output to an ordinary build with
  `--control-artifact ALIAS:OUTPUT TAR`. Check both `same_inventory` and
  `same_transport`. A repack can preserve the inventory. A changed inventory
  leaves a gap. Paths only describe the observed output.

## Interpret the result

`--assembly` selects `--relation assembled`. In JSON each hop's `record`
indexes `assembly.history`, one row per step source. Step numbers,
`replaced_by`, native report references and script/input index pairs are
zero-based. The history includes exclusions, replacements and failed checks.
`assembly.survival` counts distinct contributing source paths per output pair
against all regular files in the upstream image. A partial match can be
fully explained. A linked archive counts once even if only one member
contributes. This count describes file origins, not byte retention.

Check `coverage.gaps` before interpreting an empty result. An unmapped
destination or missing required report yields incomplete coverage. Search
limits also apply to packaging records and evidence. Invalid documents,
stale scope pins and changed attachments exit 2. Keep private analysis
results local if file names or symbols are sensitive.

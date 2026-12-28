#
#  Licensed under the Apache License, Version 2.0 (the "License");
#  you may not use this file except in compliance with the License.
#  You may obtain a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
#  Unless required by applicable law or agreed to in writing, software
#  distributed under the License is distributed on an "AS IS" BASIS,
#  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#  See the License for the specific language governing permissions and
#  limitations under the License.
#
"""Task-oriented examples shared by the standalone parsers and CAS aliases."""

EXAMPLES = {
    "bst-print": [("Show runtime dependencies from a saved graph", "--snapshot graph.json --scope run")],
    "bst-browse": [("Explore the project interactively", "-C /project image.bst")],
    "bst-snapshot": [
        ("Save dependencies and local cache state for bst-plan", "--cache-state -o graph.json image.bst"),
        ("Convert a snapshot offline", "--from-snapshot graph.bstsnap -o graph.json"),
    ],
    "bst-graph-diff": [("Fail CI on declared graph changes", "before.json after.json --check")],
    "bst-closure-diff": [("Compare runtime membership", "before.json after.json --scope run")],
    "bst-key-explain": [("Group changed keys by likely cause", "before.json after.json --group-by cause")],
    "bst-rdeps": [("List immediate consumers", "lib.bst --snapshot graph.json --direct")],
    "bst-path": [("Find a shortest dependency path", "image.bst lib.bst --snapshot graph.json")],
    "bst-paths": [("Find a path from each target", "lib.bst image.bst sdk.bst")],
    "bst-chains": [("Limit the list of dependency chains", "image.bst lib.bst --max-chains 10")],
    "bst-rebuild-select": [("Order rebuild candidates", "image.bst lib.bst --snapshot graph.json")],
    "bst-plan": [
        ("Estimate pending work without building", "image.bst"),
        ("Compare predictions with a build log", "--snapshot graph.json --actual build.log"),
    ],
    "bst-doctor": [
        ("Check installed features and trace prerequisites", "--format text"),
        ("Explain a saved trace without rebuilding", "--trace ../run.jsonl --json"),
        ("Test an isolated build and save a private report", "--probe --trace ../run.jsonl -o doctor.json"),
    ],
    "bst-trace": [
        ("Record a real build in a new file outside source directories", "-o ../run.jsonl app.bst"),
        ("Record file reads with sandbox, bundled or system strace", "--file-access -o ../files.jsonl app.bst"),
        ("Inspect one element offline, even after a failed build", "--replay ../run.jsonl --element app.bst --json"),
        (
            "Retry failed artifacts and show more task log lines",
            "--retry-failed --error-lines 80 -o ../retry.jsonl app.bst",
        ),
    ],
    "bst-usage": [
        ("Review one consumer using the original journal", "../run.jsonl --consumer app.bst"),
        ("Find providers that staged a file", "../run.jsonl --file /usr/include/lib.h"),
        ("Review missing witnesses against a matching graph", "../files.jsonl --snapshot graph.json --only-unobserved"),
    ],
    "bst-sbom": [
        ("Publish a portable release", "--export-release producer.json release --artifact base image.tar"),
        ("Check saved inventories offline", "--validate-release release --json"),
        ("Pin local releases", "--make-scope --bundle base base-dir --bundle sdk sdk-dir"),
        ("Find downstream consumers", "--release-scope scope.json --bundle base base-dir --bundle sdk sdk-dir --from-release base"),
        ("Reuse saved reports", "--report base base.json --file /usr/lib/libmedia.so --index sbom.db --index-stats"),
        ("Trace packaged files", "--release-scope scope.json --bundle base base-dir --bundle sdk sdk-dir --assembly plan.json --output base:img"),
        ("Find archives that ship the base image", "--containment release --containers-of base"),
        ("Trace the SDK back to base", "--containment release --contents-of sdk --to-output base --json"),
        ("Inventory a saved image and resolve ELF requirements", "--image image.tar --analyze-elf --json"),
        ("Explain a shipped executable offline", "--report release image.json --file /usr/bin/app"),
        ("Find a requirement in two releases", "--report old old.json --report new new.json --needed libcodec.so"),
        ("Bind a linker map to a local archive", "--image image.tar --link app app.map --archive lib.a build/lib.a"),
    ],
    "bst-cache-audit": [("Review a pre-build snapshot and its main log", "--run graph.json build.log")],
    "bst-optimize": [("Rank the largest rebuilds", "--snapshot graph.json --top 5")],
    "bst-build-history": [("Save timings for future plans", "build.log -o timings.json")],
    "bst-impact": [
        ("Find affected targets", "lib.bst --snapshot graph.json"),
        (
            "Simulate changes suggested by usage evidence",
            "--snapshot graph.json --suggest-build app.bst --trace ../files.jsonl",
        ),
    ],
    "bst-review": [("Review changes interactively", "before.json after.json")],
    "bst-lint": [("Check a snapshot against a baseline", "--baseline before.json --snapshot after.json")],
    "bst-why": [("Explain a dependency path", "image.bst lib.bst --snapshot graph.json")],
    "bst-inputs": [("Inspect resolved commands and variables", "app.bst")],
    "bst-source-files": [("Inspect configured sources", "app.bst --json")],
    "bst-artifact-files": [("Preview an installed file", "app.bst --path usr/share/app.conf")],
    "bst-origin": [("Locate the YAML setting compiler flags", "app.bst --path /env/CFLAGS")],
    "bst-du": [("Measure the runtime closure", "image.bst --scope run")],
    "bst-cas": [
        ("Search previously indexed trees", "find 'lib*.so'"),
        ("Find live owners in a project", "find 'lib*.so' image.bst"),
    ],
    "bst-elf": [("Resolve an executable against local artifacts", "--cas image.bst --path /usr/bin/app --check")],
    "bst-diff": [
        ("Inspect a changed artifact interactively", "PROJECT/ELEMENT/OLD_KEY app.bst -C /project --tui"),
        ("Compare saved archives in CI", "before.tar after.tar --archives --abidiff --diffoscope --check"),
    ],
    "bst-blame": [("Find owners in local artifacts", "--cas /usr/lib/libc++.so image.bst")],
    "bst-grep": [
        ("Search C sources across dependencies", "--deps all -g '*.{c,h}' pthread app.bst"),
        ("Search locally cached artifacts", "--in artifacts needle image.bst"),
    ],
}


def examples(prog):
    return "Examples\n" + "\n".join(f"  # {purpose}\n  {prog} {args}" for purpose, args in EXAMPLES[prog])

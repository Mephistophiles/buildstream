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
"""Compare an actual renamed file from observed and ordinary BuildStream jobs."""

import hashlib
import json

from trace_build import write


def check_assembly(root, run, trace, identity):
    project = root / "project"
    element = "copy.bst"
    write(
        project / "elements" / element,
        r"""kind: manual
build-depends:
- tools.bst
- used.bst
environment:
  LD_LIBRARY_PATH: /usr/lib
config:
  build-commands:
  - 'read -r line < /usr/include/used.h && printf "%s\n" "$line" > /buildstream-install/renamed.h'
  strip-commands: []
""",
    )
    run("bst", "build", element, cache="plain")
    job = trace("copy", element, "--file-access")
    assert identity("plain", element) == identity("observed", element)
    checkout = ("bst", "artifact", "checkout", "--deps", "none", "--no-integrate", "--tar")
    run(*checkout, "plain.tar", element, cache="plain")
    run(*checkout, "copy.tar", element)
    run(*checkout, "used.tar", "used.bst")
    journal = root / "copy.jsonl"
    header = json.loads(journal.read_text().splitlines()[0])
    event = next(
        e for e in job["file_events"] if e["provider"] == "used.bst" and e["operation"] in ("read", "pread64")
    )
    tree, size = job["digest"].split("/")
    build = {
        "id": "job",
        "producer": "buildstream",
        "repository": "demo/copy",
        "revision": "b" * 40,
        "source": ".",
        "source_state": "clean",
        "architecture": "x86_64",
        "configuration": "test",
        "run": header["run_id"],
        "attempt": job["attempt"],
    }
    spec = {
        "format_version": 1,
        "release": "headers",
        "builds": [dict(build, repository="demo/headers", revision="a" * 40, producer="fixture")],
        "outputs": [{"id": "src", "build": "job", "slot": "include"}],
    }
    write(project / "headers.json", json.dumps(spec))
    src = json.loads(
        run(
            "bst-sbom", "--export-release", "headers.json", "headers", "--artifact", "src", "used.tar", "--json"
        ).stdout
    )
    spec.update(
        release="binary",
        builds=[build],
        outputs=[
            {
                "id": "dst",
                "build": "job",
                "slot": "image",
                "element": element,
                "key": job["key"],
                "cas_tree": {"sha256": tree, "size": int(size)},
            }
        ],
        inputs=[
            {
                "id": "dep",
                "build": "job",
                "repository": "demo/headers",
                "revision": "a" * 40,
                "declaration": "elements/copy.bst",
                "release": "headers",
                "expected": src["outputs"][0]["transport"],
                "staged": {"output": "dst", **{k: event[k] for k in ("provider", "artifact", "path")}},
            }
        ],
    )
    write(project / "copy.json", json.dumps(spec))
    run(
        "bst-sbom",
        "--export-release",
        "copy.json",
        "binary",
        "--artifact",
        "dst",
        "copy.tar",
        "--verify-input",
        "dep",
        "used.tar",
        "--input-trace",
        "dep",
        str(journal),
    )
    bundles = ("--bundle", "in", "headers", "--bundle", "out", "binary")
    pins = run("bst-sbom", "--make-scope", *bundles).stdout
    write(project / "scope.json", pins)
    payload = (project / "used/usr/include/used.h").read_bytes()
    file = {"size": len(payload), "sha256": hashlib.sha256(payload).hexdigest()}
    step = {
        "operation": "copy",
        "output": "out:dst",
        "destination": dict(file, path="/renamed.h"),
        "sources": [dict(file, path=event["path"], input="out:dep", action=event["action"])],
    }
    write(
        project / "plan.json",
        json.dumps(
            {
                "format_version": 1,
                "scope_sha256": hashlib.sha256(pins.encode()).hexdigest(),
                "steps": [step],
            }
        ),
    )
    result = json.loads(
        run(
            "bst-sbom",
            "--release-scope",
            "scope.json",
            *bundles,
            "--assembly",
            "plan.json",
            "--input-trace",
            "out:dep",
            str(journal),
            "--control-artifact",
            "out:dst",
            "plain.tar",
            "--destination",
            "/renamed.h",
            "--json",
        ).stdout
    )
    assert result["coverage"]["complete"] and result["matches"][0]["output"] == "in:src", result
    assert result["assembly"]["history"][0]["trace"]["tree"] == job["digest"]
    assert result["assembly"]["controls"]["out:dst"]["same_inventory"]
    print("Verified a traced rename and independent control build", result["assembly"], flush=True)

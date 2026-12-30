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
"""Publish three repositories with the installed command and replay from bundles alone."""

import hashlib
import io
import json
import subprocess
import sys
import tarfile
from pathlib import Path
from tempfile import TemporaryDirectory

from bst_tree.api import ReleaseInputs, compare_releases


def sbom(root, *args, status=0):
    result = subprocess.run(
        [Path(sys.executable).parent / "bst-sbom", *args, "--json"],
        cwd=root,
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == status, (args, result.stderr, result.stdout[:512])
    return result.stdout


def pack(path, files):
    with tarfile.open(path, "w") as archive:
        for name, data in files.items():
            entry = tarfile.TarInfo(name)
            entry.size = len(data)
            archive.addfile(entry, io.BytesIO(data))


def publish(root, metadata=None, *, tree=None):
    files = {"codec.dat": b"codec-v1\n", "config": b"defaults\n"}
    bundles = []
    steps = []
    previous = None
    for alias, repo, rev, prefix, nested in (
        ("base", "platform/base", "a", "usr/share", None),
        ("sdk", "sdk/bundle", "b", "share", "vendor/base.tar"),
        ("product", "product/device", "c", "opt", "recovery/sdk.tar"),
    ):
        build = {
            "id": "job",
            "repository": repo,
            "revision": rev * 40,
            "source": ".",
            "source_state": "clean",
            "producer": "make",
            "architecture": "aarch64",
            "configuration": "release",
            "run": "ci-42",
            "attempt": 1,
        }
        if metadata:
            build.update(metadata.get(alias, {}))
        spec = {
            "format_version": 1,
            "release": alias + "-42",
            "builds": [build],
            "outputs": [{"id": "img", "build": "job", "slot": "image"}],
            "inputs": [],
        }
        image, source, bundle = root / (alias + ".tar"), root / (alias + ".json"), root / alias
        members = {prefix + "/" + name: data for name, data in files.items()}
        args = ["--export-release", source, bundle, "--artifact", "img", image]
        if tree and alias == "base":
            # The twin has identical transport under another key. Repacking
            # reverses member order without changing the installed tree.
            build["producer"] = "buildstream"
            output = spec["outputs"][0]
            output.update(element="tools.bst:images/base.bst", key="a" * 64, cas_tree=tree)
            spec["builds"].append(dict(build, id="other", run="ci-43"))
            spec["outputs"].extend([
                dict(output, id="twin", build="other", key="b" * 64),
                dict(output, id="repack", slot="repack"),
            ])
            repack = root / "repack.tar"
            pack(repack, dict(reversed(list(members.items()))))
            args.extend(["--artifact", "twin", image, "--artifact", "repack", repack])
        if previous:
            upstream, old_image, old_prefix = previous
            manifest = json.loads(upstream)
            origin = manifest["builds"][0]
            spec["inputs"].append(
                {
                    "id": "dep",
                    "build": "job",
                    "kind": "archive",
                    "declaration": "vendor.lock",
                    "line": 3,
                    "repository": origin["repository"],
                    "revision": origin["revision"],
                    "release": manifest["release"],
                    "output": "img",
                    "architecture": "aarch64",
                    "manifest_sha256": hashlib.sha256(upstream).hexdigest(),
                    "expected": manifest["outputs"][0]["transport"],
                }
            )
            args.extend(["--verify-input", "dep", old_image])
            members[nested] = old_image.read_bytes()
            for name, data in files.items():
                identity = {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}
                steps.append(
                    {
                        "output": alias + ":img",
                        "operation": "copy",
                        "sources": [{"input": alias + ":dep", "path": f"/{old_prefix}/{name}", **identity}],
                        "destination": {"path": f"/{prefix}/{name}", **identity},
                    }
                )
        pack(image, members)
        source.write_text(json.dumps(spec))
        raw = sbom(root, *args)
        assert sbom(root, "--validate-release", bundle, "--expect-manifest", hashlib.sha256(raw).hexdigest()) == raw
        bundles.append((alias, bundle))
        previous = raw, image, prefix
    for name, _ in bundles:
        (root / (name + ".tar")).unlink()
        (root / (name + ".json")).unlink()
    if tree:
        repack.unlink()
    return bundles, steps


def inventory(root, *roots):
    rows = [
        {
            "format_version": 1,
            "query": "cas-inventory",
            "scope": "all",
            "cas_directory": "/private-worker/cas",
            "refs_directory": "/private-worker/refs",
        },
        {"type": "package", "element": "private/base", "bytes": 0, "exclusive_bytes": 0},
        *(
            {"type": "ref", "alias": str(i), "strong_key": "a" * 64, "files": tree, "buildtree": None}
            for i, tree in enumerate(roots)
        ),
        {"type": "end", "refs": len(roots), "packages": 1, "complete": True, "unique_bytes": 0},
    ]
    path = root / "inventory.jsonl"
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    return path


def variant_exercise(root, inventory, tree):
    """Reuse the three releases after unloading the worker's CAS and refs."""
    bundles, steps = publish(root, tree=tree)
    bindings = [arg for alias, directory in bundles for arg in ("--bundle", alias, directory)]
    scope = root / "scope.json"
    scope.write_bytes(sbom(root, "--make-scope", *bindings))
    digest = hashlib.sha256(scope.read_bytes()).hexdigest()
    full, partial = root / "full.json", root / "partial.json"
    for plan, records in ((full, steps), (partial, steps[:2])):
        plan.write_text(json.dumps({"format_version": 1, "scope_sha256": digest, "steps": records}))
    required = root / "expected.json"
    paths = [{"output": "product:img", "path": "/opt/codec.dat"}]
    required.write_text(json.dumps({"format_version": 1, "scope_sha256": digest, "paths": paths}))
    variant = [inventory, "private/base", "a" * 64, "platform/base", "tools.bst:images/base.bst"]
    selector = ["--cas-variant", *variant]
    search = ["--release-scope", scope, *bindings]

    def replay(name, args, status=0):
        index = root / (name + ".db")
        direct = sbom(root, *args, status=status)
        for _ in range(2):
            assert sbom(root, *args, "--index", index, status=status) == direct
        for private in (b"private/base", b"private-worker", bytes(inventory)):
            assert private not in direct and private not in index.read_bytes()
            assert all(private not in path.read_bytes() for _, bundle in bundles for path in bundle.iterdir())
        return json.loads(direct)

    for relation in ("declared", "verified", "contained", "assembled"):
        args = ["--assembly", full] if relation == "assembled" else ["--relation", relation]
        result = replay(relation, [*search, *selector, *args])
        assert result["coverage"]["complete"]
        assert result["starts"] == result["cas_variant"]["candidates"] == ["base:img", "base:repack"]
        assert result["cas_variant"]["ambiguous"]
        assert result["cas_variant"]["declarations"]["base:twin"] == {"same_key": False, "files": "matched"}
        assert {m["output"] for m in result["matches"]} == {"sdk:img", "product:img"}
        for match in result["matches"]:
            for path in match["paths"]:
                assert path[0]["source"] == "base:img"
                assert all(relation in hop["relations"] for hop in path)
    archive = result["outputs"]["base:img"]["transport"]["sha256"]
    assert json.loads(sbom(root, *search, "--digest", archive))["starts"] == ["base:img", "base:twin"]
    assert not json.loads(sbom(root, *search, "--digest", tree["sha256"]))["starts"]

    comparison = ["--compare-releases", scope, scope, *selector, "--require-complete"]
    for side, plan in (("before", full), ("after", partial)):
        comparison.extend([f"--{side}-assembly", plan, f"--{side}-expectations", required])
        for alias, directory in bundles:
            comparison.extend([f"--{side}-bundle", alias, directory])
    review = replay("review", comparison, 2)
    assert review == compare_releases(
        ReleaseInputs(scope, bundles, assembly=full, expectations=required),
        ReleaseInputs(scope, bundles, assembly=partial, expectations=required),
        cas_variant=variant, require_complete=True,
    )
    assert review["expectations"]["after"]["paths"][0]["reason"] == "unmapped-destination"
    return list(map(str, comparison)), review


def exercise(root):
    bundles, steps = publish(root)
    bindings = [arg for alias, directory in bundles for arg in ("--bundle", alias, directory)]
    scope = root / "scope.json"
    scope.write_bytes(sbom(root, "--make-scope", *bindings))
    plan = {"format_version": 1, "scope_sha256": hashlib.sha256(scope.read_bytes()).hexdigest(), "steps": steps}
    full, partial = root / "full.json", root / "partial.json"
    full.write_text(json.dumps(plan))
    # Leave the product and its config step unchanged, omit only the codec copy.
    plan["steps"] = [s for s in steps if s["destination"]["path"] != "/opt/codec.dat"]
    partial.write_text(json.dumps(plan))
    selector = ["--output", "base:img"]
    for query in (
        ["--relation", "verified"],
        ["--relation", "contained"],
        ["--assembly", full, "--source-path", "/usr/share/codec.dat"],
    ):
        args = ["--release-scope", scope, *bindings, *selector, *query]
        direct = sbom(root, *args)
        result = json.loads(direct)
        assert result["coverage"]["complete"]
        routes = {row["output"]: row["paths"] for row in result["matches"]}
        assert set(routes) == {"sdk:img", "product:img"}
        assert [hop["consumer"] for hop in routes["product:img"][0]] == ["sdk:img", "product:img"]
        for _ in range(2):
            assert sbom(root, *args, "--index", root / "scope.db") == direct

    args = [
        "--compare-releases",
        scope,
        scope,
        *selector,
        "--source-path",
        "/usr/share/codec.dat",
        "--before-assembly",
        full,
    ]
    for side in ("before", "after"):
        for alias, directory in bundles:
            args.extend([f"--{side}-bundle", alias, directory])
    control = [*args, "--after-assembly", full]
    complete = json.loads(sbom(root, *control, "--require-complete"))
    assert complete["coverage"]["complete"] and len(complete["changes"]) == 2
    assert all(row["changes"] == ["unchanged"] for row in complete["changes"])
    denied = json.loads(sbom(root, *control, "--forbid-provider", "platform/base", status=1))
    assert denied["policy"]["findings"]
    args.extend(["--after-assembly", partial, "--require-complete"])
    result = json.loads(sbom(root, *args, status=2))
    assert result == compare_releases(
        ReleaseInputs(scope, bundles, assembly=full),
        ReleaseInputs(scope, bundles, assembly=partial),
        output="base:img",
        source_path="/usr/share/codec.dat",
        require_complete=True,
    )
    assert result["policy"]["status"] == 2
    assert result["coverage"]["gaps"] == [
        {"reason": "unmapped-destination", "record": "product:img", "side": "after", "path": "/opt/codec.dat"}
    ]
    assert {row["output"]: row["changes"] for row in result["changes"]} == {
        "product:img": ["missing-evidence"],
        "sdk:img": ["unchanged"],
    }
    # The required destination is independent of either plan. Only pinned
    # bundles remain. Equal bytes at the SDK do not explain the product.
    expected = root / "expected.json"
    target = {"output": "product:img", "path": "/opt/codec.dat"}
    expected.write_text(json.dumps({"format_version": 1, "scope_sha256": plan["scope_sha256"], "paths": [target]}))
    required = [*args, "--before-expectations", expected, "--after-expectations", expected]
    index = root / "review.db"
    for old, new in ((partial, partial), (full, partial), (partial, full), (full, full)):
        command = required.copy()
        command[command.index("--before-assembly") + 1] = old
        command[command.index("--after-assembly") + 1] = new
        gaps = [
            {"side": side, "record": target["output"], "path": target["path"], "reason": "unmapped-destination"}
            for side, file in (("before", old), ("after", new)) if file == partial
        ]
        status = 2 if gaps else 0
        direct = sbom(root, *command, status=status)
        assert sbom(root, *command, "--index", index, status=status) == direct
        review = json.loads(direct)
        assert review == compare_releases(
            ReleaseInputs(scope, bundles, assembly=old, expectations=expected),
            ReleaseInputs(scope, bundles, assembly=new, expectations=expected),
            output="base:img", source_path="/usr/share/codec.dat", require_complete=True, index=index,
        )
        assert review["coverage"] == {"complete": not gaps, "gaps": gaps}
        assert not review["policy"]["findings"]
        changes = {row["output"]: row["changes"] for row in review["changes"]}
        assert changes["sdk:img"] == ["unchanged"]
        if len(gaps) == 2:
            assert "product:img" not in changes
        else:
            assert changes["product:img"] == ["missing-evidence" if gaps else "unchanged"]
    return list(map(str, args)), result


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        exercise(Path(directory))
    with TemporaryDirectory() as directory:
        root = Path(directory)
        variant_exercise(root, inventory(root, "c" * 64 + "/73"), {"sha256": "c" * 64, "size": 73})

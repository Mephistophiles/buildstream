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
"""Probe installed bst-sbom with real LLVM and GCC outputs and identical stripped copies."""

import hashlib
import json
import subprocess
import tarfile
import tempfile
from pathlib import Path


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check(directory, mode):
    directory.mkdir()

    def run(*args):
        return subprocess.check_output(args, cwd=directory, text=True, timeout=60)

    (directory / "decode.cc").write_text('extern "C" int decode(void) { return 41; } int decode(int v) { return v; }')
    (directory / "discarded.c").write_text("int discarded(void) { return 0; }")
    (directory / "media.c").write_text("extern int decode(void); int media(void) { return decode() + 1; }")
    gcc = mode == "gcc"
    for src in ("decode", "discarded", "media"):
        source = src + (".cc" if src == "decode" else ".c")
        run("gcc" if gcc else "clang", "-O2", "-fPIC", "-flto" if gcc else f"-flto={mode}", "-c", source)
    run("gcc-ar" if gcc else "llvm-ar", "rcs", "libcodec.a", "decode.o", "discarded.o")
    (directory / "libscript.so").write_text("GROUP ( libcodec.a )")
    if gcc:
        run(
            "gcc",
            "-O2",
            "-flto",
            "-shared",
            "-nostdlib",
            "-save-temps",
            "-Wl,--no-demangle,-Map=media.map",
            "media.o",
            "libscript.so",
            "-o",
            "libmedia.so",
        )
    else:
        run(
            "ld.lld",
            "--save-temps",
            "--no-demangle",
            "-shared",
            "-Map=media.map",
            "media.o",
            "libscript.so",
            "-o",
            "libmedia.so",
        )
    with tarfile.open(directory / "image.tar", "w") as tar:
        tar.add(directory / "libmedia.so", arcname="usr/lib/libmedia.so")
    archive = "./libcodec.a" if gcc else "libcodec.a"
    resolution = "libmedia.so.res" if gcc else "libmedia.so.resolution.txt"
    flags = ("bst-sbom", "--image", "image.tar", "--format", "json")
    provider = sha(directory / "libcodec.a")
    result = run(
        *flags,
        "--link",
        "libmedia.so",
        "media.map",
        "--archive",
        archive,
        "libcodec.a",
        "--lto",
        "libmedia.so",
        resolution,
        "--script",
        "libmedia.so",
        "libscript.so",
        "--provider",
        provider,
    )
    report = json.loads(result)
    print(mode, report["lto"], report["scripts"], flush=True)
    (member,) = report["members"]
    assert member["member"] == "decode.o" and member["lto_symbols"] == ["_Z6decodei", "decode"]
    assert report["scripts"][0]["inputs"][0]["status"] == "matched"
    assert report["selection"]["matches"][0]["path"] == "/usr/lib/libmedia.so"
    (directory / "image.json").write_text(result)
    return provider


def check_ambiguity(directory):
    flags = ["bst-sbom", "--image", "stripped.tar", "--format", "json"]
    for variant in ("a", "b"):
        (directory / variant).write_text(variant)
        original, stripped = variant + ".so", variant + ".stripped"
        subprocess.run(
            ["objcopy", "--add-section", ".debug_extra=" + variant, "libmedia.so", original],
            cwd=directory,
            check=True,
            timeout=20,
        )
        subprocess.run(["strip", "-o", stripped, original], cwd=directory, check=True, timeout=20)
        flags.extend(("--transform", "strip", original, stripped))
    assert sha(directory / "a.so") != sha(directory / "b.so")
    assert sha(directory / "a.stripped") == sha(directory / "b.stripped")
    with tarfile.open(directory / "stripped.tar", "w") as tar:
        tar.add(directory / "a.stripped", arcname="usr/lib/libmedia.so")
    flags.extend(("--provider", sha(directory / "a.so")))
    selection = json.loads(subprocess.check_output(flags, cwd=directory, timeout=20))["selection"]
    assert not selection["matches"] and selection["possible"][0]["path"] == "/usr/lib/libmedia.so"


def main(root):
    flags = ["bst-sbom", "--format", "json"]
    providers = {}
    for mode in ("full", "thin", "gcc"):
        providers[mode] = check(root / mode, mode)
        flags.extend(("--report", mode, root / mode / "image.json"))
    flags.extend(("--provider", providers["thin"]))
    images = json.loads(subprocess.check_output(flags, timeout=20))["images"]
    assert len(images) == 3
    for image in images:
        assert bool(image["matches"]) == (providers[image["name"]] == providers["thin"])
    check_ambiguity(root / "thin")
    print("Verified Full LTO, ThinLTO, GCC, library scripts, image isolation and ambiguous strip outputs.")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="bst-sbom-lto-") as workdir:
        main(Path(workdir))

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
"""Resolve a plugin profile before pipx changes the suite or its links."""

import argparse
import json
import subprocess
import sys
import venv
from importlib.metadata import distributions
from pathlib import Path

# The fresh-install interpreter has no bst-tools dependencies.
SUITE = Path(__file__).resolve().parent
sys.path.insert(0, str(SUITE / "src"))
from bst_tools.tree.plugin_profile import LIVE_BST_VERSION, normalize, read_profile


def supports(command, *options):
    result = subprocess.run([*command, "--help"], capture_output=True, text=True)
    return result.returncode == 0 and all(option in result.stdout for option in options)


def resolve(stage, update, uv, requirements):
    # For updates sys.executable belongs to the disposable copy, never the
    # published environment. Fresh resolution must ignore host packages.
    resolver = stage / "resolver"
    target = sys.executable if update else str(resolver / "bin/python")
    if uv and supports([uv, "pip", "install"], "--dry-run", "--output-format"):
        if not update:
            venv.create(resolver, with_pip=False)
        command = [uv, "pip", "install", "--python", target, "--dry-run", "--output-format", "json", "--quiet"]
        report = json.loads(subprocess.check_output([*command, *requirements], text=True))
        if not report.get("dry_run"):
            raise ValueError("Expected a uv dry-run report")
        changes = {}
        for row in report["changes"]:
            if row["action"] == "installed":
                changes[normalize(row["name"])] = row["version"]
            elif row["action"] != "uninstalled":
                raise ValueError("Unsupported uv dry-run action")
        return changes

    # Older uv lacks JSON reports. A temporary pip can target the copied
    # environment through --python without seeding pip into bst-tools.
    pip = [target, "-I", "-m", "pip"]
    options = ("--dry-run", "--report")
    if not update or not supports([*pip, "install"], *options):
        venv.create(resolver, with_pip=True)
        pip = [resolver / "bin/python", "-I", "-m", "pip"]
        if update:
            pip.extend(["--python", target])
        if not supports([*pip, "install"], *options):
            raise ValueError("Need pip with install --dry-run --report or uv with JSON dry runs")
    path = stage / "report.json"
    subprocess.run(
        [
            *pip,
            "--disable-pip-version-check",
            "--no-input",
            "install",
            "--dry-run",
            "--report",
            path,
            "--quiet",
            *requirements,
        ],
        check=True,
    )
    return {
        normalize(row["metadata"]["name"]): row["metadata"]["version"]
        for row in json.loads(path.read_text())["install"]
    }


def prepare(stage, profile, constraints, suite_spec, extras, uv):
    pins = read_profile(profile)
    limits = read_profile(constraints, constraints=True) if constraints else {}
    requirements = [f"{name}=={value}" for name, value in pins.items()]
    rules = [
        f"BuildStream=={LIVE_BST_VERSION}",
        *requirements,
        *(k + v for k, v in limits.items()),
    ]
    lock = stage / "constraints.txt"
    lock.write_text("\n".join(rules) + "\n")
    installed = {}
    update = not suite_spec
    if update:
        if Path(sys.prefix) != stage / "venvs/bst-tools":
            raise ValueError("Expected a staged bst-tools interpreter")
        installed = {normalize(d.name): d.version for d in distributions() if d.name}
        if installed.get("buildstream") != LIVE_BST_VERSION or "bst-tools" not in installed:
            raise ValueError("Install or update bst-tools with --force --trace before adding plugins")
        suite_spec = f"bst-tools[{extras}]=={installed['bst-tools']}"
    print(f"Checking {', '.join(requirements)} with {rules[0]} (pipx {'uv' if uv else 'pip'})", flush=True)
    changes = resolve(stage, update, uv, ["-c", str(lock), suite_spec, rules[0], *requirements])
    for name, version in sorted(changes.items()):
        if installed.get(name) != version:
            print(f"  {name}  {installed.get(name, 'absent')} -> {version}")
    # pipx inject processes one package at a time. Lock both changes and
    # already satisfied dependencies, then compare the candidate to this plan.
    resolved = {name: v for name, v in installed.items() if name not in ("pip", "setuptools", "wheel")}
    resolved.update(changes)
    rules.extend(f"{name}=={v}" for name, v in sorted(resolved.items()))
    lock.write_text("\n".join(rules) + "\n")
    (stage / "resolved.json").write_text(json.dumps(resolved))
    (stage / "plugins.txt").write_text("\n".join(requirements) + "\n")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", type=Path)
    parser.add_argument("profile")
    parser.add_argument("--constraints")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--suite")
    mode.add_argument("--extras")
    parser.add_argument("--uv")
    args = parser.parse_args()
    try:
        prepare(args.stage, args.profile, args.constraints, args.suite, args.extras, args.uv)
    except subprocess.CalledProcessError as error:
        raise SystemExit("Plugin resolution failed. No installation changes made.") from error
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise SystemExit(f"Plugin preflight failed. No installation changes made. {error}") from error


if __name__ == "__main__":
    main()

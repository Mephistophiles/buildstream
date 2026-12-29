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


def prepare(stage, profile, constraints, suite_spec):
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
    python = sys.executable
    # The caller uses the existing pipx interpreter for both plugin-only
    # updates and --force. Never report the system packages as installed.
    if (
        not suite_spec
        or sys.prefix != sys.base_prefix
        and (Path(sys.prefix) / "pipx_metadata.json").is_file()
    ):
        installed = {normalize(d.name): d.version for d in distributions() if d.name}
    if not suite_spec:
        if (
            installed.get("buildstream") != LIVE_BST_VERSION
            or "bst-tools" not in installed
        ):
            raise ValueError(
                "Install or update bst-tools with --force --trace before adding plugins"
            )
        suite_spec = "bst-tools[trace]"
    else:
        # Never use a global pip, including during a fresh preview.
        venv.create(stage / "resolver", with_pip=True)
        python = str(stage / "resolver/bin/python")
    report = stage / "report.json"
    print(f"Checking {', '.join(requirements)} with {rules[0]}", flush=True)
    subprocess.run(
        [
            python,
            "-I",
            "-m",
            "pip",
            "--disable-pip-version-check",
            "--no-input",
            "install",
            "--dry-run",
            "--report",
            str(report),
            "--quiet",
            "-c",
            str(lock),
            suite_spec,
            rules[0],
            *requirements,
        ],
        check=True,
    )
    # pipx inject processes one package at a time. Constrain every step to
    # the joint solution, including any transitive dependency changes.
    for row in json.loads(report.read_text())["install"]:
        name = normalize(row["metadata"]["name"])
        version = row["metadata"]["version"]
        if installed.get(name) != version:
            print(f"  {name}  {installed.get(name, 'absent')} -> {version}")
        rules.append(f"{name}=={version}")
    lock.write_text("\n".join(rules) + "\n")
    (stage / "plugins.txt").write_text("\n".join(requirements) + "\n")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", type=Path)
    parser.add_argument("profile")
    parser.add_argument("--constraints")
    parser.add_argument("--suite")
    args = parser.parse_args()
    try:
        prepare(args.stage, args.profile, args.constraints, args.suite)
    except subprocess.CalledProcessError as error:
        raise SystemExit(
            "Plugin resolution failed. No installation changes made."
        ) from error
    except (OSError, ValueError) as error:
        raise SystemExit(
            f"Plugin preflight failed. No installation changes made. {error}"
        ) from error


if __name__ == "__main__":
    main()

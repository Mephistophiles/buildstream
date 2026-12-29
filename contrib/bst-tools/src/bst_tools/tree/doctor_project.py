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
"""Metadata-only plugin checks and explicit, bounded target loading."""

import re
import sys
from pathlib import Path

from bst_tools.core.process import CommandRunner
from bst_tools.core.project import command_base

from .live_context import own_bst, plugin_inventory
from .plugin_profile import normalize


def _matches(version, pin):
    try:
        # Available with BuildStream. Keep the offline wheel dependency-free.
        from packaging.specifiers import InvalidSpecifier, Specifier
    except ImportError:
        return version == pin
    try:
        return Specifier("==" + pin).contains(version, prereleases=True)
    except (InvalidSpecifier, ValueError):
        return False


def plugins(add, versions, expected, *, show_names):
    inventory = plugin_inventory()
    if inventory is None:
        add(
            "plugins.private",
            "blocked" if expected else "warning",
            "Cannot read bst-tools plugin metadata.",
        )
        return
    installed = {name: version for name, version, _ in inventory}
    add(
        "plugins.private",
        "ok",
        f"Found {len(installed)} Python plugin distributions in bst-tools.",
    )
    if show_names:
        for name, version in sorted(installed.items()):
            # Exclude local version labels, entry point values and filesystem locations.
            match = re.match(r"[0-9]{1,5}(?:\.[0-9]{1,5}){0,3}", version)
            versions["plugin." + name] = match[0] if match else "unknown"
    for name, pin in expected.items():
        key = "plugins.pin." + name
        if name not in installed:
            add(
                key,
                "blocked",
                "Missing plugin distribution or BuildStream entry points in bst-tools.",
                "Check the selected profile and install it with install-bst-tools.sh --plugins FILE.",
            )
        elif not _matches(installed[name], pin):
            add(
                key,
                "blocked",
                "Installed plugin version differs from the selected pin.",
                "Preview the profile with --plugins FILE --dry-run before updating.",
            )
        else:
            add(key, "ok", "Plugin distribution matches the selected pin.")


def _failure(stderr):
    # Only expose a distribution identifier from a recognized diagnostic.
    # BuildStream can include project paths, element names and option values.
    match = re.search(
        r"No package metadata was found for ([a-zA-Z0-9._-]+)\s*$", stderr, re.MULTILINE
    )
    if match:
        try:
            name = normalize(match[1])
        except ValueError:
            pass
        else:
            return f"Missing Python distribution {name}."
    if (
        "package-version-conflict" in stderr
        or "Version conflict encountered while loading" in stderr
    ):
        return "Installed plugin version conflicts with the project requirement."
    if (
        "plugin-not-found" in stderr
        or "does not contain a" in stderr
        and "plugin named" in stderr
    ):
        return "The installed distribution lacks the required plugin entry point."
    return "Target load failed. Check project configuration, plugins and local IPC."


def _load(argv, timeout, *, cwd=None):
    try:
        result = CommandRunner()(argv, timeout=timeout, limit=256 * 1024, cwd=cwd)
    except OSError:
        return "blocked", "Cannot start the selected BuildStream command."
    if result.timed_out:
        return "unknown", "Target load timed out."
    if result.truncated:
        return "unknown", "Target load exceeded the diagnostic limit."
    if result.returncode:
        return "blocked", _failure(result.stderr)
    if not result.stdout.strip():
        return "unknown", "BuildStream returned no target."
    return "ok", "Target loaded successfully."


def probe(add, args, runtime, *, recorder):
    """Use the selected live CLI and the recorder interpreter independently."""
    target = args.probe_project
    if not target.strip():
        raise ValueError("--probe-project requires a nonempty target")
    tail = [
        "--no-interactive",
        "show",
        "--deps",
        "none",
        "--format",
        "%{name}",
        "--",
        target,
    ]
    if runtime:
        base = command_base(args.directory, args.option, runtime=runtime)
        status, message = _load(base + tail, args.timeout)
        shared = own_bst(runtime.executable)
        source = "bst-tools" if shared else "external"
        add("project.live", status, f"Live bst ({runtime.source}, {source}). {message}")
    else:
        shared = False
        add("project.live", "blocked", "No live BuildStream executable selected.")
    if not recorder:
        add("project.recorder", "skipped", "The pinned Linux recorder is unavailable.")
    elif shared:
        add(
            "project.recorder",
            status,
            "Same bst-tools environment as the live query. " + message,
        )
    else:
        # Never substitute an external bst for the recorder. Use the same CLI
        # entry point as the worker and keep the project out of sys.path[0].
        argv = [
            sys.executable,
            "-c",
            "from buildstream._frontend import cli; cli.main(prog_name='bst')",
        ]
        argv += [
            "--no-colors",
            "--strict",
            "-C",
            str(Path(args.directory or ".").absolute()),
        ]
        for name, value in args.option:
            argv += ["--option", name, value]
        status, message = _load(argv + tail, args.timeout, cwd=sys.prefix)
        add("project.recorder", status, "Recorder in bst-tools. " + message)

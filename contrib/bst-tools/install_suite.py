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
"""Install a verified candidate before changing pipx commands."""

import argparse
import fcntl
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

SUITE = Path(__file__).resolve().parent
sys.path.insert(0, str(SUITE))
import pipx_links
from install_plugins import normalize, read_profile


def arguments():
    parser = argparse.ArgumentParser(prog="install-bst-tools.sh", description=__doc__, allow_abbrev=False)
    add = parser.add_argument
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--force", action="store_true", help="Update the suite and reapply the installed profile")
    mode.add_argument("--migrate", action="store_true", help="Switch from the legacy bst-cas environment")
    mode.add_argument("--rollback", action="store_true", help="Restore retained legacy bst-cas commands")
    mode.add_argument("--recover", action="store_true", help="Undo interrupted publication and exit")
    ui = parser.add_mutually_exclusive_group()
    ui.add_argument("--headless", action="store_true", help="Omit the TUI")
    ui.add_argument("--tui", action="store_true", help="Enable the TUI on a headless installation")
    add("--trace", action=argparse.BooleanOptionalAction, help="Include the recorder (default on Linux)")
    native = parser.add_mutually_exclusive_group()
    native.add_argument("--system-strace", action="store_true", help="Use only sandbox or system strace")
    native.add_argument("--private-strace", action="store_true", help="Include a private static tracer")
    add("--provenance", action="store_true", help="Install YAML history separately after publication")
    add("--plugins", type=Path, help="Add or update package==version pins")
    add("--constraints", type=Path, help="Additional plugin constraints")
    add("--dry-run", action="store_true", help="Resolve plugins without installing")
    add("--wheelhouse", type=Path, help="Install from a prepared local directory of wheels without index access")
    args = parser.parse_args()
    if (args.rollback or args.recover) and len(sys.argv) != 2:
        parser.error("--rollback and --recover must be used alone")
    if (args.constraints or args.dry_run) and not args.plugins:
        parser.error("--constraints and --dry-run require --plugins FILE")
    if args.trace is False and (args.plugins or args.private_strace):
        parser.error("Plugin profiles and private strace require --trace")
    if args.wheelhouse and args.provenance:
        parser.error("Install the independent provenance backend separately")
    return args


def pipx_value(key):
    value = subprocess.check_output(["pipx", "environment", "--value", key], text=True).strip()
    if not value:
        raise SystemExit(f"Cannot determine {key}")
    if key == "PIPX_DEFAULT_PYTHON":
        value = shutil.which(value) or value
    return Path(value).absolute()


def metadata(root):
    data = json.loads((root / "pipx_metadata.json").read_text())
    if data["main_package"]["package"] != "bst-tools" or root.is_symlink() or (root / "bin").is_symlink():
        raise SystemExit(f"Refusing to replace unmanaged environment {root}")
    return data


def relocate(root, old, new):
    # Pipx embeds absolute paths in metadata. pip/venv also embed the
    # interpreter path in console scripts (including shell trampolines).
    # Never follow interpreter symlinks to the system Python.
    for path in [root / "pipx_metadata.json", root / "pyvenv.cfg", *(root / "bin").iterdir()]:
        if path.is_symlink() or not path.is_file():
            continue
        raw = path.read_bytes()
        if path.name == "pipx_metadata.json":
            src, dst = (json.dumps(str(p))[1:-1].encode() for p in (old, new))
        else:
            src, dst = os.fsencode(old), os.fsencode(new)
        if src in raw:
            if b"\0" in raw:
                raise SystemExit(f"Cannot safely relocate binary {path.name}")
            path.write_bytes(raw.replace(src, dst))


def offline(house):
    wheels = list(house.glob("bst_tools-*-py3-none-any.whl"))
    if len(wheels) != 1:
        raise SystemExit("Expected exactly one bst_tools suite wheel in --wheelhouse")
    for key in list(os.environ):
        if key.startswith(("PIP_", "UV_")):
            del os.environ[key]
    os.environ.update(
        UV_NO_CONFIG="1",
        UV_OFFLINE="1",
        UV_NO_INDEX="1",
        UV_FIND_LINKS=house.as_uri(),
        UV_NO_BUILD="1",
        UV_NO_CACHE="1",
        UV_PYTHON_DOWNLOADS="never",
        PIP_CONFIG_FILE=os.devnull,
        PIP_NO_INDEX="1",
        PIP_FIND_LINKS=house.as_uri(),
        PIP_ONLY_BINARY=":all:",
        PIP_NO_CACHE_DIR="1",
        PIP_DISABLE_PIP_VERSION_CHECK="1",
    )
    return wheels[0]


def profile(args, live, stage):
    data = metadata(live) if live.exists() else {}
    extras = data.get("main_package", {}).get("package_or_url", "").partition("[")[2].rstrip("]").split(",")
    injected = data.get("injected_packages", {})
    trace = args.trace if args.trace is not None else ("trace" in extras if data else sys.platform == "linux")
    tui = args.tui or not args.headless and ("tui" in extras if data else True)
    private = (
        trace
        and not args.system_strace
        and (
            args.private_strace
            or os.getenv("BST_TOOLS_STRACE_WHEEL")
            or "trace" not in extras
            or "bst-tools-strace" in injected
        )
    )
    pins = {}
    if trace:
        for name, item in injected.items():
            name = normalize(name)
            if name == "bst-tools-strace":
                continue
            if item["include_apps"]:
                raise SystemExit(f"Cannot replay manually exposed apps from {name}")
            # Older pipx environments injected the engine separately. The
            # trace extra now owns its pin, even when upgrading that engine.
            if name != "buildstream":
                pins[name] = item["package_version"]
    if args.plugins:
        if not trace:
            raise SystemExit("Install the recorder with --force --trace to add plugins.")
        pins.update(read_profile(args.plugins))
    selected = stage / "selected.txt"
    selected.write_text("".join(f"{key}=={value}\n" for key, value in pins.items()))
    limits = args.constraints or live / ".bst-tools-constraints"
    if args.constraints or limits.exists():
        read_profile(limits, constraints=True)
        shutil.copyfile(limits, stage / "limits.txt")
    return "cas,elf" + (",tui" if tui else "") + (",trace" if trace else ""), bool(private), pins


def installer_backend(candidate):
    # Existing environments retain their backend even if pipx defaults change.
    if candidate.exists():
        backend = metadata(candidate).get("backend", "pip")
    else:
        result = subprocess.run(
            ["pipx", "environment", "--value", "PIPX_RESOLVED_BACKEND"], capture_output=True, text=True
        )
        # pipx before backend selection supported only pip.
        backend = result.stdout.strip() if result.returncode == 0 else "pip"
    if backend not in ("pip", "uv"):
        raise SystemExit(f"Unsupported pipx backend {backend!r}")
    return backend


def prepare(args, live, stage, shared):
    stage.mkdir(mode=0o700)
    candidate = stage / "venvs/bst-tools"
    plugins_only = live.exists() and args.plugins and not (args.force or args.migrate)
    if plugins_only and (args.headless or args.tui or args.system_strace or args.private_strace or args.provenance):
        raise SystemExit("Use --force for suite installation flags, or specify only the plugin profile.")
    extras, private, pins = profile(args, live, stage)
    spec = f"{offline(args.wheelhouse.resolve()) if args.wheelhouse else SUITE}[{extras}]"
    env = dict(
        os.environ,
        UV_LINK_MODE="copy",
        PIPX_HOME=str(stage),
        PIPX_BIN_DIR=str(stage / "bin"),
        PIPX_MAN_DIR=str(stage / "man"),
        PIPX_SHARED_LIBS=str(shared),
    )
    if plugins_only:
        private = "bst-tools-strace" in metadata(live)["injected_packages"]
        shutil.copytree(live, candidate, symlinks=True)
        relocate(candidate, live, candidate)
    if pins:
        backend = installer_backend(candidate)
        python = candidate / "bin/python" if plugins_only else pipx_value("PIPX_DEFAULT_PYTHON")
        command = [python, "-I", SUITE / "install_plugins.py", stage, stage / "selected.txt"]
        if backend == "uv":
            command.extend(["--uv", pipx_value("PIPX_UV_BINARY")])
        if plugins_only:
            command.extend(["--extras", extras])
        else:
            command.extend(["--suite", spec])
        if (stage / "limits.txt").exists():
            command.extend(["--constraints", stage / "limits.txt"])
        subprocess.run(command, check=True, env=env)
        if args.dry_run:
            print("Preview only. No installation changes made.")
            return
        for key in ("PIP_CONSTRAINT", "UV_CONSTRAINT"):
            env[key] = (env.get(key, "") + " " + (stage / "constraints.txt").as_uri()).strip()

    def pipx(*command):
        subprocess.run(["pipx", *command], check=True, env=env)

    if not plugins_only:
        pipx("install", spec)
        if private:
            cache = live.parent.parent / "bst-tools-wheels"
            build = [candidate / "bin/python", "-I", SUITE / "build_strace.py", cache]
            if args.wheelhouse:
                build.append("--offline")
            tracer_env = os.environ.copy()
            saved = live / ".bst-tools-strace-sha256"
            if saved.exists() and not tracer_env.get("BST_TOOLS_STRACE_WHEEL") and not args.private_strace:
                tracer_env.setdefault("BST_TOOLS_STRACE_SHA256", saved.read_text().strip())
            wheel = subprocess.check_output(build, env=tracer_env, text=True).strip()
            pipx("inject", "bst-tools", wheel)
            if expected := tracer_env.get("BST_TOOLS_STRACE_SHA256"):
                (candidate / saved.name).write_text(expected.lower() + "\n")
    if pins:
        pipx("inject", "--force", "bst-tools", *(stage / "plugins.txt").read_text().splitlines())
        if (stage / "limits.txt").exists():
            shutil.copyfile(stage / "limits.txt", candidate / ".bst-tools-constraints")
    pipx("runpip", "bst-tools", "check")
    tracer = "private" if private else "system/sandbox" if "trace" in extras else "tracing disabled"
    subprocess.run(
        [candidate / "bin/python", "-I", SUITE / "verify_install.py", stage / "selected.txt", tracer], check=True
    )
    print(f"Selected strace mode is {tracer}.")
    return candidate, metadata(candidate)["main_package"]["apps"]


def install(args, state, live, directory):
    if args.recover:
        return
    if args.rollback:
        names = metadata(live)["main_package"]["apps"]
        changes = pipx_links.plan(live.parent, directory, "rollback", names)
        pipx_links.switch(state, live, directory, changes)
        return
    legacy = live.parent / "bst-cas/bin/bst-cas"
    if not args.migrate and (directory / "bst-cas").is_symlink() and (directory / "bst-cas").resolve() == legacy:
        raise SystemExit("Found legacy bst-cas. Use --migrate to retain it and switch links.")
    if live.exists() and not (args.force or args.migrate or args.plugins):
        names = metadata(live)["main_package"]["apps"]
        changes = pipx_links.plan(live.parent, directory, "install", names)
        pipx_links.switch(state, live, directory, changes)
        print("bst-tools already installed. Use --force to update.")
        return
    prepared = prepare(args, live, state / "stage", pipx_value("PIPX_SHARED_LIBS"))
    if not prepared:
        return
    candidate, names = prepared
    mode = "migrate" if args.migrate else "install"
    changes = pipx_links.plan(live.parent, directory, mode, names, candidate)
    relocate(candidate, candidate, live)
    pipx_links.switch(state, live, directory, changes, candidate)
    print(f"Using {len(names)} commands from {live} in {directory}")


def main():
    args = arguments()
    venvs = pipx_value("PIPX_LOCAL_VENVS").resolve()
    directory = pipx_value("PIPX_BIN_DIR").resolve()
    live = venvs / "bst-tools"
    state = venvs.parent / ".bst-tools-installer"
    venvs.mkdir(parents=True, exist_ok=True)
    state.mkdir(mode=0o700, exist_ok=True)
    with (state / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        pipx_links.recover(state, live)
        try:
            install(args, state, live, directory)
        finally:
            pipx_links.recover(state, live)
        if args.provenance:
            print("Suite is active. Installing independent provenance backend.", flush=True)
            subprocess.run([SUITE / "install-provenance.sh"], check=True)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        raise SystemExit(f"Installation failed. {error}") from error

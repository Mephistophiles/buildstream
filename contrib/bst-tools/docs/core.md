# Installing and upgrading bst-tools

## Install from this checkout

Use pipx and Python 3.10 or later. Set `PIPX_DEFAULT_PYTHON` to select the
interpreter. Run these commands from the repository root.

```sh
./contrib/install-bst-tools.sh
./contrib/install-bst-tools.sh --force     # Update after git pull
pipx runpip bst-tools check
```

The installer manages one environment named `bst-tools`. It includes the
`cas`, `elf` and `tui` extras by default. Use `--headless` on a fresh install
to omit the TUI. On Linux the installer also enables live tracing and
installs the private static strace wheel described below. The old
`--trace` spelling still works. Use `--no-trace` to skip both on a fresh
install. Add `--provenance` for the separate private provenance runtime.
Repeat desired flags on updates.
Use `pipx ensurepath` if the bin directory is missing from PATH.
Remove the new environment with `pipx uninstall bst-tools`.

## Choosing BuildStream

On Linux the default installer puts BuildStream 2.8.2 inside the
`bst-tools` pipx environment. You can run `bst-snapshot`, `bst-browse`,
source queries and artifact tools without installing a separate `bst`
or changing system Python. The installer leaves the public `bst` name
alone. In a project directory, try

```sh
bst-doctor
bst-snapshot app.bst -o app.json
bst-print --snapshot app.json
```

| `BST_TOOLS_BST` | Selection for live queries |
| --- | --- |
| Unset or `auto` | First executable `bst` on PATH, then the one in the tools virtual environment |
| `private` | Only the executable inside the tools virtual environment |
| Executable path or command name | Only that executable, with no shell or extra arguments |

```sh
BST_TOOLS_BST=private bst-snapshot app.bst
BST_TOOLS_BST=/opt/project/bin/bst bst-inputs app.bst
```

Selection happens once per operation, including browser inspections.
A rejected project or a failed checkout keeps the original error. An
unavailable explicit choice fails immediately. On a fresh `--no-trace`
installation provide an external `bst` for live queries. Offline commands
ignore the setting. Portable command examples such as `bst-blame --commands`
keep the generic name `bst`. To run a raw command with the pipx copy, use
`"$(pipx environment --value PIPX_LOCAL_VENVS)/bst-tools/bin/bst" --version`.

`bst-trace` always uses its pinned Python adapter. The optional private
YAML history launcher still takes precedence for provenance queries.
Each engine needs its own project plugins.

## Project plugin profiles

Keep a reviewed [list of pins](../examples/plugins.txt) alongside your
project. Select it explicitly when installing the tools. The installer
never reads plugin requirements from `project.conf`. From the checkout
root, preview and install the example with optional
[constraints](../examples/plugin-constraints.txt).

```sh
pins=contrib/bst-tools/examples/plugins.txt
limits=contrib/bst-tools/examples/plugin-constraints.txt
./contrib/install-bst-tools.sh --plugins "$pins" --constraints "$limits" --dry-run
./contrib/install-bst-tools.sh --plugins "$pins" --constraints "$limits"
bst-doctor --plugins "$pins" --check
```

Use one exact `distribution==version` per line. Blank lines and `#`
comments are allowed. Each UTF-8 file is limited to 64 KiB. Constraints
can also specify ranges such as `requests>=2.32,<3`. Use a single line
per normalized name. URLs, extras, markers, nested files and pip options
are rejected. Put index configuration in your trusted pip settings.

| Installation | What to select |
| --- | --- |
| Fresh Linux worker | Add `--plugins FILE` to the normal install. The private recorder requires BuildStream 2.8.2. |
| Headless worker | Add `--headless` on first install or a suite update. The private engine remains available. |
| Existing tools with tracing | Use `--plugins FILE` alone to inject or update the selected pins. Omitted plugins stay installed. Add `--force` and repeat desired flags to update the suite too. |
| Fresh `--no-trace` | Manage plugins with the external engine. To use profiles, install the suite with `--force --trace --plugins FILE`. |
| YAML history | `--provenance` separately installs its own runtime. Manage [additional history plugins](../README.md#configuration-provenance) in that runtime. Profiles affect only bst-tools. |

The preview asks pip to resolve the requested set together with the
recorder pin before pipx changes the environment. Fresh installations
and suite updates resolve the checkout in a temporary venv. Plugin-only
updates resolve against the installed tools. Use a Python with venv and
pip supporting `install --dry-run --report`. Resolution may download
packages and run build backends, so use trusted inputs even for previews.
A preview covers Python dependencies. Native tracer preparation and
provenance installation are separate. Applying the profile resolves it
again, constrains pipx to the resulting versions and runs `pip check`.
A later installation failure can still require manual recovery.

Next, [check a trusted target](doctor.md#check-a-project) to compare
the live engine and recorder. Neither the system Python nor a separate
pipx installation of BuildStream is a destination for these plugins.

## Private strace wheel on Linux

The installer injects `bst-tools-strace` into the same pipx environment.
Only the bst-tools commands are published. Existing `bst` and `strace`
commands on PATH stay untouched. Check the result with `bst-doctor --probe`.

On Linux x86-64 and AArch64 the first install builds a native wheel
from [strace 6.13](https://strace.io/files/6.13/strace-6.13.tar.xz).
The [builder](../build_strace.py) checks the source SHA-256 before
extraction, disables optional libraries and secondary ABIs, and rejects
an ELF with an interpreter or dynamic segment. It needs a native C
compiler, static libc, Linux headers, make, binutils, tar and xz.
The wheel contains the executable, matching source, build recipe and
license files. Updates reuse the wheel in the `bst-tools-wheels`
directory next to the pipx venv directory. Remove the cached wheel
to force a rebuild. For offline source builds set
`BST_TOOLS_STRACE_SOURCE` to the verified upstream tarball.

For a worker without a compiler, download and unpack the matching
`bst-tools-strace-X64` or `bst-tools-strace-ARM64` artifact from a
trusted **bst-tools-core** Actions run. Those wheels use musl.
Pass the path to the wheel, keeping the file available to pipx.

```sh
export BST_TOOLS_STRACE_WHEEL=/path/to/bst_tools_strace-6.13-py3-none-linux_x86_64.whl
./contrib/install-bst-tools.sh --force
bst-doctor --probe
```

Use `--system-strace` to skip building and injecting the wheel, for
example on another Linux architecture. It leaves any previously injected
wheel in place. Use `pipx uninject bst-tools bst-tools-strace` to remove it.
Direct pip installs of the base package remain lightweight. The `trace`
extra installs BuildStream, and the native wheel can be installed from
a trusted file with pip in the same environment.

## Migrate from the bst-cas environment

The [previous installer](https://github.com/Mephistophiles/buildstream/blob/a6c1616afd62b88287376f8aae71dff241e51258/contrib/install-bst-tools.sh)
used one environment named `bst-cas` and injected six more packages.
A regular update refuses to take its links. To switch, run

```sh
./contrib/install-bst-tools.sh --migrate
bst-print --help
pipx runpip bst-tools check
```

The installer stages pipx links privately, checks dependencies, then validates
all destinations before replacing links individually. A regular file or a
link to a foreign installation blocks the switch, including with `--force`.
Review `pipx list` and resolve conflicts first. The script keeps both
environments. To restore a complete previous suite with all 32 executables,
run `./contrib/install-bst-tools.sh --rollback`. Rollback removes the
new suite’s own `bst-doctor` link when the legacy environment lacks it. Run `--migrate` to switch
forward again. Neither operation moves the CAS index or provenance runtime.
For manual pip installations use a new virtual environment so uninstalling an
old wheel cannot remove a shared command or the compatibility package.

## Optional features

The base install is `python -m pip install ./contrib/bst-tools`. Combine extras
as needed, for example `python -m pip install './contrib/bst-tools[cas,elf]'`.

| Extra | Adds |
| --- | --- |
| `cas` | protobuf for the local index and CAS consumers |
| `elf` | pyelftools for ELF parsing |
| `tui` | Textual and Rich for interactive commands |
| `trace` | BuildStream 2.8.2 for the live Linux recorder |
| `all` | All four runtime extras |
| `test` | pytest, asyncio support and JSON Schema validation |

Install project plugins where `bst` runs. Live tracing needs them in the
recorder's environment. External analyzers, ripgrep and sandbox utilities
remain separate. See the [command guides](../README.md#commands).

## Package layout

| Previous distribution | Implementation | Public interface |
| --- | --- | --- |
| `bst-tree` | `bst_tools.tree` | 27 commands and `bst_tree.api` v1 |
| `bst-cas` | `bst_tools.cas` | `bst-cas` |
| `bst-elf` | `bst_tools.elf` | `bst-elf` |
| `bst-blame` | `bst_tools.blame` | `bst-blame` |
| `bst-grep` | `bst_tools.grep` | `bst-grep` |
| `bst-diff` | `bst_tools.diff` | `bst-diff` |
| `bst-tools-core` | `bst_tools.core` | Internal helpers |

The [API contract](../API.md) covers the stable Python surface and graph
reports. CLI options, exit codes and saved formats are unchanged. Internal
Python modules moved with their domains. The Midnight Commander plugin is
separate.

## Library modules

- `project`: strict public bst command construction, framed multiline `show`
  templates/parser, selected artifact graphs, dependency paths, source/workspace
  contexts and resolved configuration. It imports no BuildStream internals.
- `process`: bounded output, timeouts, binary stdout sinks, process-group
  cancellation, a text CLI adapter, and streaming child ownership.
- `archive`: safe manifest parsing, duplicate/ancestor/hardlink validation,
  SHA-256 inventory, bounded previews and verified private materialization.
- `paths`: artifact-root path normalization; no host path lookup.
- `cli`: [shared options](cli.md), numeric argument types, checks, diagnostics
  and optional TUI dependency checks.
- `ui`: optional Rich diff styling, with no Textual screens or application imports.

The [development guide](../README.md#development) covers suite tests.
The base-wheel smoke test exercises every help page, selected offline
queries and the missing-extra diagnostics without BuildStream or Textual.

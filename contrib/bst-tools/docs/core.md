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
Use `pipx ensurepath` if the bin directory is missing from PATH.

## Updates and recovery

Use `--force` to update the suite. By default the installer keeps the
installed TUI, recorder and private or system strace choices. It reads
injected package versions from pipx metadata and replays the selected
plugin pins and saved constraints. To change the selection, pass explicit
flags such as `--tui`, `--headless`, `--trace`, `--system-strace` or
`--private-strace`. A full `--no-trace` update omits the recorder,
its plugins and the native wheel. Keep your profile files for re-enabling
them later. Older installations without saved constraints need
`--plugins FILE --constraints FILE` once. The supported profile covers
pip-origin plugins without exposed apps. Manually installed packages
outside pipx metadata are not copied on a full update.

The [installer](../install_suite.py) takes an exclusive lock in
`$PIPX_HOME/.bst-tools-installer`. Allow space for both installations
on the same filesystem. Avoid concurrent manual pipx operations.
The candidate uses its own pipx home and private command directory.
Plugin-only changes start from a copy of the active environment.
The installer runs `pipx runpip bst-tools check`, compares entry points with pipx metadata,
executes every tool's `--help` and checks selected plugins and the private
tracer. It then rewrites candidate script paths and pipx metadata for the
final location. The old directory stays available for recovery until the
new commands are published and the final `bst-print --help` succeeds.

The directory renames and individual link changes have a short switch
window. Pause workers during updates. A failure during preparation leaves
the old commands in place. A publication error triggers immediate recovery.
After a killed installer the next invocation replays the pending journal
first. To recover without starting another update, use the same pipx home
and run

```sh
./contrib/install-bst-tools.sh --recover
pipx runpip bst-tools check
bst-print --help
```

If another process replaced a managed link, inspect that conflict and
retry recovery. Keep the journal and staged directory until it succeeds.
The recovery command is safe to repeat. A committed update discards the
old candidate backup. Only [legacy migration](#migrate-from-the-bst-cas-environment)
uses `--rollback`. After recovery, `pipx uninstall bst-tools` removes the
active environment and its owned links. The wheel cache, retained legacy
environment and independent history runtime have separate lifetimes.

`--provenance` runs after the suite commits. A failure there exits nonzero
and leaves the new suite active. Fix the backend prerequisites and retry
`./contrib/bst-tools/install-provenance.sh` separately.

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
are rejected. Use trusted index settings for your pipx backend.

| Installation | What to select |
| --- | --- |
| Fresh Linux worker | Add `--plugins FILE` to the normal install. The private recorder requires BuildStream 2.8.2. |
| Headless worker | Add `--headless` on first install or a suite update. The private engine remains available. |
| Existing tools with tracing | Use `--plugins FILE` alone to inject or update the selected pins. Omitted plugins stay installed. Add `--force` and repeat desired flags to update the suite too. |
| Fresh `--no-trace` | Manage plugins with the external engine. To use profiles, install the suite with `--force --trace --plugins FILE`. |
| YAML history | `--provenance` separately installs its own runtime. Manage [additional history plugins](../README.md#configuration-provenance) in that runtime. Profiles affect only bst-tools. |

The preview checks the pins and constraints together with the suite,
its selected extras and the pinned recorder. Plugin-only updates work on
a disposable copy of the installed environment. Fresh installs and
`--force` resolve the chosen suite in an empty environment. The installer
reads the existing pipx backend for updates and the pipx default for new
environments. It uses the native uv JSON dry run when available. For pip
it checks support for `install --dry-run --report`. Older uv versions can
use a temporary venv with pip supporting `--python` for the preview.
This fallback requires Python with venv and ensurepip. No system pip or
pip injection into the uv recorder is required.

Resolution may download packages and run build backends. Use trusted
inputs even for previews. Pass the same `--wheelhouse DIR` to preview
and apply for offline operation. Applying resolves again, constrains
pipx to the selected versions and verifies the installed candidate before
switching any commands. A preview covers Python dependencies only.
Native tracer preparation and provenance installation are separate.
See [updates and recovery](#updates-and-recovery) for interrupted publication.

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
directory next to the pipx venv directory. The local cache key includes
the pinned source digest, complete builder script and compiler selection.
The builder checks the cached checksum on reuse. Remove that local cache
entry to force a rebuild. For offline source builds set
`BST_TOOLS_STRACE_SOURCE` to the verified upstream tarball.

For a worker without a compiler, download and unpack the matching
`bst-tools-strace-X64` or `bst-tools-strace-ARM64` artifact from a
trusted **bst-tools-core** Actions run. Those wheels use musl.
Take the SHA-256 from the trusted build log or a separately authenticated
manifest. A checksum computed only from an untrusted download provides
no assurance of its origin. The installer checks the digest, filename,
internal platform tag and static ELF payload before injection.

```sh
export BST_TOOLS_STRACE_WHEEL=/path/to/bst_tools_strace-6.13-py3-none-linux_x86_64.whl
export BST_TOOLS_STRACE_SHA256="$trusted_digest"
./contrib/install-bst-tools.sh --force --trace --private-strace
bst-doctor --probe
```

The supplied wheel is copied to a digest-specific cache. After unsetting
both variables, plain `--force` rechecks the saved digest and cached file.
Use `--force --system-strace` to remove the private wheel on an update.
Use `--force --private-strace` to select the local build again. The installer
prints the selected mode. Check `trace.bundled-strace` or `host.strace` in
`bst-doctor` and use `--probe` to exercise the sandbox.
Direct pip installs of the base package remain lightweight. The `trace`
extra installs BuildStream, and the native wheel can be installed from
a trusted file with pip in the same environment.

## Offline installation

Prepare on a trusted connected machine with matching Linux architecture,
Python minor version and ABI. From the repository root, use a temporary
virtual environment and an empty wheel directory. This example includes
pipx, its shared pip, the build requirements, all runtime extras and
the example plugins. Keep the source checkout for the installer scripts.

```sh
python3 -m venv /tmp/bst-prep
house="$PWD/wheelhouse"
pins=contrib/bst-tools/examples/plugins.txt
limits=contrib/bst-tools/examples/plugin-constraints.txt
/tmp/bst-prep/bin/python -m pip wheel --wheel-dir "$house" \
  'pipx==1.4.3' 'pip>=23.1' 'setuptools>=77' wheel \
  './contrib/bst-tools[cas,elf,tui,trace]' -r "$pins" -c "$limits"
tracer=$(/tmp/bst-prep/bin/python -I contrib/bst-tools/build_strace.py /tmp/bst-wheels)
cp "$tracer" "$house/"
(cd "$house" && sha256sum ./*.whl > SHA256SUMS)
```

Transfer the checkout, pins and wheelhouse. Authenticate the manifest
independently before using it. On the offline machine with Python and
venv support, verify the files, then use an existing pipx or bootstrap
one in its own venv. Keep exactly one suite wheel in the directory.

```sh
house="$PWD/wheelhouse"
(cd "$house" && sha256sum -c SHA256SUMS)
python3 -m venv "$HOME/.local/venvs/pipx"
export PATH="$HOME/.local/venvs/pipx/bin:$PATH"
python -m pip install --no-index --find-links "$house" 'pipx==1.4.3'
export BST_TOOLS_STRACE_WHEEL="$house/bst_tools_strace-6.13-py3-none-linux_$(uname -m).whl"
export BST_TOOLS_STRACE_SHA256=$(awk '/bst_tools_strace-/ {print $1}' "$house/SHA256SUMS")
./contrib/install-bst-tools.sh --wheelhouse "$house" \
  --plugins contrib/bst-tools/examples/plugins.txt \
  --constraints contrib/bst-tools/examples/plugin-constraints.txt
```

For system strace, omit tracer preparation and both tracer variables
and add `--system-strace`. For headless installations omit `tui` during
preparation and pass `--headless`. Repeat `--wheelhouse DIR` on offline
updates. This mode disables pip indexes, caches and source distributions,
and prevents tracer downloads. Use trusted wheels with local dependencies.
Network isolation remains the worker's responsibility. The separate
provenance build is outside this procedure. The [CI exercise](../tests/core/pipx_recovery.sh)
runs after preparation in a network namespace without external interfaces.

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

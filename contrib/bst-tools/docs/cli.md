# Command-line conventions and CAS migration

All 33 commands come from the same `bst-tools` wheel. Use `--version` to
identify that wheel and `--help` for the options supported by a command.
Help and version queries work without BuildStream or optional extras.

For feature checks and a private trace support report, see [bst-doctor](doctor.md).

## Finding the next command

Every `--help` includes task-based examples. For saved files, `bst-trace`,
`bst-usage`, `bst-snapshot` and `bst-sbom` can also suggest commands with the actual
filenames and element names. Suggestions are printed to stderr and never
executed. They use POSIX shell quoting.

| Mode | When to use it |
| --- | --- |
| `--hints auto` (default) | Terminal stderr with the default output or a text report |
| `--hints always` | Redirected logs or a JSON report where you also want suggestions on stderr |
| `--hints never` | Suppress suggestions and the recording reminder. BuildStream diagnostics still appear. |

For example, after saving a trace, run `bst-usage ../run.jsonl` to see
staged providers. With a matching strict snapshot, add `--snapshot graph.json`
to distinguish direct build roles. When a direct build dependency lacks a
witness, the command can suggest an offline `bst-impact` simulation. Evidence
from a failed build or a truncated recording never prompts this simulation.
[Diagnosing a failed build](../README.md#diagnosing-a-failed-build) explains
how to find the original task log.

### Following SBOM evidence

```sh
bst-sbom --image image.tar --json --hints always > image.json
bst-sbom --image image.tar --analyze-elf --json > audited.json
bst-sbom --report release audited.json --needed libcodec.so
```

The first command inventories the archive. If it contains ELF files,
the hint shows how to add `--analyze-elf` using the ELF extra. Save that
analysis before searching for library requirements. For an unresolved
requirement, check the named root and consumer together. For an unbound
member, supply the exact archive from the link with `--archive MAP_PATH FILE`.
A missing binding alone says nothing about whether the code shipped.

Hints cover the first three inventories separately. They use explicit input
paths and omit custom loader settings. For those settings, save the native
inventory first and search it with `--report`. A saved inventory cannot
supply missing ELF evidence without the original tar.

## Project selection

Use `-C DIR` or `--directory DIR` for live project queries. Repeat
`--option NAME VALUE` for each BuildStream project option. The short form
is `-o NAME VALUE` where available. In `bst-snapshot` and `bst-trace`,
`-o FILE` selects the output file, so use the long form for project options.
`bst-build-history` also keeps `-o FILE` for output.

```sh
bst-snapshot -C /project --option arch aarch64 -o image.json image.bst
bst-blame -C /project -o arch aarch64 --cas -d run --jsonl /usr/bin/app image.bst
bst-elf -C /project -o arch aarch64 --cas -d run --format json image.bst
```

`-d` / `--deps` selects BuildStream dependencies. Choices are `none`,
`run`, `build` and `all`. Defaults stay specific to the task. Search with
`bst-grep` defaults to `none`, ownership with `bst-blame` or project
`bst-cas find` to `all`, and `bst-elf` to `run`. A trace without `--deps`
leaves selection to `bst build`. Graph commands use `--scope` to restrict
traversal of an existing graph. These options are independent.

## Output and CI

| Result | Explicit format | Short spelling |
| --- | --- | --- |
| One JSON document, including ELF, SBOM, diffs and CAS index operations | `--format json` | `--json` |
| JSON Lines from `bst-blame`, `bst-grep` and project `bst-cas find` | `--format jsonl` | `--jsonl` or the original `--json` |

For streamed results, parse each line separately and check the exit code
after reading the stream. `bst-cas --json` selects the native format of the
subcommand. Existing scripts keep the same framing and report schemas.
Text commands with `--color` accept `auto`, `always` or `never`. Automatic
color respects `NO_COLOR`.

Defaults and specialized formats remain available. For example,
`bst-snapshot` infers storage from the filename unless you specify a format.
`--json` forces uncompressed JSON. `bst-trace --json` affects the report,
leaving trace records in the output file unchanged. `bst-browse` and
`bst-review` are interactive only.

Where offered, `--check` requests status 1 for the condition in command
help. Queries can also return 1 for no matches, including an empty ELF
selection. Usage and operation errors normally return 2. Interruption
normally returns 130. Keep stderr separate. A failed operation may also
produce a JSON error document or a stream error record. See the
[exit status table](../API.md#report-families-and-exit-status) for incomplete
evidence, truncated searches and command-specific policies.

## Migrating bst-cas commands

| Supported spelling | Equivalent standalone command |
| --- | --- |
| `bst-cas blame PATH TARGET` | `bst-blame --cas PATH TARGET` |
| `bst-cas elf TARGET --json` | `bst-elf --cas TARGET --format json` |
| `bst-cas grep PATTERN TARGET` | `bst-grep --in artifacts PATTERN TARGET` |
| `bst-cas grep-sources PATTERN` | `bst-grep --in cached-sources PATTERN` |
| `bst-cas find NAME TARGET` | `bst-blame --cas --glob '*/NAME' TARGET` |
| `bst-cas find 'usr/lib/*.so' TARGET` | `bst-blame --cas --glob '/usr/lib/*.so' TARGET` |

Quote globs to prevent shell expansion. A basename includes the artifact
root and nested directories. A pattern containing a slash is anchored at
the artifact root. Keep `bst-cas find NAME` without targets for historical
index queries. `index`, `index-cache`, `stats` and `prune` stay in `bst-cas`.

The aliases call the same handlers in process, without searching PATH for
another installed command or changing the environment. Live queries still
need `bst` and content searches need `rg`. Both grep modes in the table
select local CAS automatically. Keep `--cas` on standalone blame and ELF
queries to retain local-only access. Move any global `--cas-directory` and
`--cas-index` values to the standalone command. A value supplied after an
alias overrides the global value. See [CAS discovery](cas.md#search-without-configuring-cas-paths).

### Compatibility window

The aliases remain supported throughout the 0.x series. No removal is
scheduled and no deprecation warning is added to command output. Any
future removal requires a major release and at least one full minor release
with a published deprecation notice, migration examples and compatibility
tests. CI compares the legacy and standalone commands during this window.

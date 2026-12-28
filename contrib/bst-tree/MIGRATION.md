# Migrating from the bst-tree dispatcher

The standalone commands ship in the same `bst-tree` distribution. The
compatibility period starts with this change and lasts through at least
one release containing these replacements. Scripts can migrate now.
Removal requires a separate announcement after checking remaining consumers.
The package name and the `bst_tree` Python namespace stay in place so pip,
pipx and existing imports continue to work.

## Commands and output

Keep the existing positional arguments unless noted. Move global project
options after the new executable. Use `--option NAME VALUE` with
`bst-snapshot` because `-o FILE` selects its output.

| Previous invocation | Replacement | Output and options |
| --- | --- | --- |
| `bst-tree tree` | `bst-print` | Text tree or JSON with `query: "tree"`, including `--match` and `--scope`. |
| `bst-tree browse` | `bst-browse` | Same interactive tree. Pass a filename for offline use. |
| `bst-tree snapshot` | `bst-snapshot` | Keep `-o FILE`. Omitting it now writes JSON to stdout. Readers accept snapshots v1 through v3. |
| `bst-tree diff` | `bst-graph-diff` | Same flat, tree, JSON and TUI formats. Keep `--reverse`, field filters and `--check`. |
| `bst-tree diff --semantic` or `diff --scope S` | `bst-closure-diff` | Drop `--semantic`, retain scope and targets. Use `--format text` for the old semantic text layouts or `--format json` for the same report. |
| `bst-tree diff --explain` | `bst-graph-diff --explain` or `bst-closure-diff --explain` for semantic comparisons | Keep `--history` for captured YAML and `--format json` for the nested `explanation`. Closure field filters affect only the explanation. `bst-key-explain` emits the explanation alone. |
| `bst-tree diff --semantic --tui` | `bst-closure-diff --tui --explain` | Opens the original combined inspector. Omit `--explain` for the dedicated closure UI. Use `bst-review` for a unified review including artifacts. |
| `bst-tree rdeps` | `bst-rdeps` | Keep `--direct` for direct consumers. |
| `bst-tree path`, `paths`, `chains` | `bst-path`, `bst-paths`, `bst-chains` | Same text paths and JSON. Chain truncation still exits 3. |
| `bst-tree rebuild` | `bst-rebuild-select` | Same shell-quoted element list and JSON selection. Remove `--max-chains` for these formats. |
| `bst-tree rebuild --format chains` | `bst-chains` | Same route lines and limit. Drop `--format chains`, keep `--max-chains N`. |
| `bst-tree inspect` | `bst-inputs` | Omit `--section build`. The JSON report retains `query: "inspect"`. |
| `bst-tree inspect --section sources` | `bst-source-files` | Retain `--checkout`, `--files` and preview options as needed. |
| `bst-tree inspect --section artifacts` | `bst-artifact-files` | Keep `--pull` to request a download and `--path` for a preview. |
| `bst-tree origin` | `bst-origin` | Same provenance reports and YAML override history. |
| `bst-tree size` | `bst-du` | Same size reports and scope options. |

## CI example

```sh
# Before
bst-tree -o arch aarch64 snapshot image.bst -o new.json
bst-tree diff old.json new.json --semantic --scope run --explain --format json --check

# After
bst-snapshot --option arch aarch64 image.bst -o new.json
bst-closure-diff old.json new.json --scope run --explain --format json --check
```

With `--check`, the diff commands return 1 for changes in their own
comparison and 0 otherwise. An explanation does not change that decision.
Invalid inputs return 2. Compare stdout and exit codes before switching a
pipeline. Error messages may identify the new executable. Project wrappers
and downstream scripts outside this repository need their own checks.

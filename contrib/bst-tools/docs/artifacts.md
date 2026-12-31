# Reading artifact files

Choose the source before reading any files. A missing object in a local
operation makes that result incomplete. No reader falls back to checkout.

| Command | Current local CAS | Saved tar, no project | Live access that may fetch |
| --- | --- | --- | --- |
| `bst-du` | `--cas TARGET` | `--archive OWNER TAR` or [`--snapshot GRAPH --export-manifest FILE`](../README.md#offline-size-evidence) | `TARGET` or `TARGET --export-dir DIR` |
| `bst-elf` | `--cas TARGET` | `--archive OWNER TAR` | `TARGET` for selected cached artifacts |
| `bst-blame` | `--cas PATH TARGET` | `--archive OWNER TAR PATH` | `--compare-content` or `--diff` for overlapping files |
| `bst-grep` | `--in artifacts PATTERN TARGET` | `--archive OWNER TAR PATTERN` | `--checkout PATTERN TARGET` |
| `bst-diff` | `--cas OLD.bst NEW.bst` | `--archives OLD.tar NEW.tar` | two live elements or artifact refs |

Repeat `--archive` with distinct owner labels. These labels carry no project
key or dependency path. Default `bst-blame` uses local listings only. Default
`bst-grep` still searches sources. Live artifact exports use `--deps none`
and `--no-integrate`. JSON exposes the possibility of a fetch as `may_fetch`
in coverage, the grep artifact summary or the diff report. It does not
measure network traffic.

## Local access

Install the `cas` extra. `--cas` discovers the cache from BuildStream's user
configuration. `--cas-directory DIR` and `BST_CAS_DIRECTORY` also select CAS
for artifact commands. `--cas-index FILE` and `BST_CAS_INDEX` locate a
derived SQLite index outside the cache. Saved tar inputs ignore CAS environment
defaults and reject explicit CAS options. Unset `BST_CAS_DIRECTORY` before
requesting a live checkout.

For current elements the tools query `bst show` in batches before and after
loading their trees. A changed key or tree invalidates that owner. Owners
sharing a tree remain distinct. A warm read checks the directory objects
and file availability again. Content reads verify the blob digest, reusing
verification while the file identity and stat signature remain unchanged.

`bst-cas find` can search [indexed history](cas.md) without a project.
`bst-diff --cas-trees OLD_HASH/SIZE NEW_HASH/SIZE` reads two exact local
files-tree digests. Neither operation infers current ownership from history.
Use the digest of the REAPI Directory for artifact files, not a cache key.
CAS records the executable flag but lacks full Unix modes, uid and gid.
For whole-archive diffoscope reports use tar inputs. For CAS use `--path`.

## Python interface for suite commands

[bst_tools.artifacts](../src/bst_tools/artifacts.py) is an internal interface.
The [public graph API](../API.md) retains its v1 contract.

```python
from bst_tools.artifacts import open_cas, read_many
from bst_tools.core.project import Project

with open_cas() as index:
    for result in read_many({"app.bst": None}, project=Project(), index=index):
        artifact = result.require()
        for row in artifact.listing():
            if row["kind"] == "file":
                print(artifact.provider, row["path"], row["digest"], row["size"])
                with artifact.stream(row["path"].lstrip("/")) as content:
                    print(content.read(4))
```

Supply expected keys when a graph already provides them. Choose one backend
per call with `index=`, `archives={owner: path}` or `export=True`. Read
`result.error` to preserve partial coverage or call `require()` to fail fast.
Consume a live export before advancing the iterator. Keep the index open
throughout CAS reads. File digests are SHA-256 and logical byte length.
Inventory keys are relative, listing paths are rooted. Private copies for
external tools never link to the cache or follow target symlinks.

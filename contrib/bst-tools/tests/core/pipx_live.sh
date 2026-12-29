#!/usr/bin/env bash
# Test only the links published by pipx. The venv's bin directory stays off PATH.
set -euo pipefail
export PATH="$PIPX_BIN_DIR:/usr/bin:/bin"
unset BST_TOOLS_BST PYTHONPATH
if command -v bst; then echo 'Unexpected public bst' >&2; exit 1; fi
root=$(mktemp -d)
trap 'rm -rf -- "$root"' EXIT
export XDG_CONFIG_HOME="$root/config" XDG_CACHE_HOME="$root/cache"
if [[ ${1:-} == --no-trace ]]; then
    if bst-snapshot app.bst 2>"$root/error"; then exit 1; fi
    grep -q 'bst is missing from PATH' "$root/error"
    bst-print --snapshot contrib/bst-tools/tests/tree/contracts/after.json >/dev/null
    exit 0
fi
cd "$root"
mkdir elements source
cat > project.conf <<'EOF'
name: pipxtest
min-version: '2.0'
element-path: elements
options:
  feature:
    type: bool
    description: Test option
    default: false
EOF
printf 'kind: import\nsources:\n- kind: local\n  path: source\n' > elements/app.bst
echo private_engine > source/message
bst-snapshot --option feature true app.bst -o snapshot.json
bst-trace --option feature true -o run.jsonl app.bst
bst-usage run.jsonl --snapshot snapshot.json --json > usage.json
bst-artifact-files -o feature true app.bst --path message --json > artifact.json
bst-blame -o feature true /message app.bst
bst-grep -o feature true private_engine app.bst
bst-doctor --json > doctor.json
python3 - <<'PY'
import json
from pathlib import Path
snapshot = json.loads(Path("snapshot.json").read_text())
assert snapshot["metadata"]["options"] == {"feature": "true"}
assert snapshot["targets"] == ["app.bst"]
usage = json.loads(Path("usage.json").read_text())
assert usage["compatibility"] == {"status": "matching", "reasons": []}, usage
assert usage["context"]["plugins_sha256"] == snapshot["metadata"]["plugins_sha256"]
header = Path("run.jsonl").read_text().splitlines()[0]
assert "pipxtest" not in header and "feature" not in header
assert json.loads(Path("artifact.json").read_text())["preview"]["text"] == "private_engine\n"
doctor = json.loads(Path("doctor.json").read_text())
assert doctor["versions"]["bst"] == doctor["versions"]["BuildStream"] == snapshot["metadata"]["bst_version"]
check = next(c for c in doctor["checks"] if c["id"] == "host.bst")
assert check["status"] == "ok" and "private" in check["detail"], check
PY

mkdir external
cat > external/bst <<'EOF'
#!/bin/sh
echo "external project rejected" >&2
exit 7
EOF
chmod +x external/bst
export PATH="$root/external:$PATH"
if bst-snapshot app.bst 2>error; then exit 1; fi
grep -q 'external project rejected' error
BST_TOOLS_BST=private bst-snapshot app.bst -o forced.json
BST_TOOLS_BST=/missing bst-print --snapshot forced.json >/dev/null

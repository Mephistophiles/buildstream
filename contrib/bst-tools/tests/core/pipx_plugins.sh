#!/usr/bin/env bash
# Run after the suite has been installed in the disposable pipx CI home.
set -euo pipefail
root=$(mktemp -d)
trap 'rm -rf -- "$root"' EXIT
export PATH="$PIPX_BIN_DIR:$PATH" XDG_CONFIG_HOME="$root/config" XDG_CACHE_HOME="$root/cache"
unset BST_TOOLS_BST PYTHONPATH
installer=./contrib/install-bst-tools.sh
suite="$PIPX_HOME/venvs/bst-tools"
cp -R contrib/bst-tools/tests/core/plugin_fixture "$root/plugin"
python -m pip wheel --no-deps -w "$root/wheels" "$root/plugin"
sed -i 's/version = "1.0"/version = "2.0"/; s/BuildStream>=2.8/BuildStream<2.8/' "$root/plugin/pyproject.toml"
python -m pip wheel --no-deps -w "$root/wheels" "$root/plugin"
PIPX_HOME="$root/other" PIPX_BIN_DIR="$root/external" pipx install 'BuildStream==2.8.2'
export PIP_FIND_LINKS="$root/wheels" PIP_NO_INDEX=1 BST_TOOLS_BST=private
export UV_FIND_LINKS="$root/wheels" UV_NO_INDEX=1 UV_OFFLINE=1
mkdir -p "$root/project/elements"
cat > "$root/project/project.conf" <<'EOF'
name: profilefixture
min-version: '2.0'
element-path: elements
plugins:
- origin: pip
  package-name: bst-demo-fixture==1.0
  elements:
  - demoplugin
EOF
echo 'kind: demoplugin' > "$root/project/elements/demo.bst"
echo 'bst-demo-fixture==1.0' > "$root/pins"
echo 'bst-demo-fixture==2.0' > "$root/bad"
echo 'buildstream>=2.8,<2.9' > "$root/constraints"
echo 'buildstream<2.8' > "$root/conflict"
echo 'pyelftools<0.32' > "$root/extra-conflict"

probe=(bst-doctor -C "$root/project" --probe-project demo.bst --check --json)
assert_missing() {
    local status=0
    "${probe[@]}" > "$root/report.json" || status=$?
    test "$status" = 1
    python - "$root/report.json" "$1" <<'PY'
import json, sys
with open(sys.argv[1]) as stream:
    checks = {c["id"]: c for c in json.load(stream)["checks"]}
assert checks["project.live"]["status"] == "blocked", checks
assert "bst-demo-fixture" in checks["project.live"]["detail"], checks
assert checks["project.recorder"]["status"] == sys.argv[2], checks
PY
}
inventory() {
    "$1" -I - <<'PY'
from importlib.metadata import distributions
for name, version in sorted((d.name, d.version) for d in distributions() if d.name):
    print(name, version)
PY
}
snapshot_other() {
    inventory python
    inventory "$root/other/venvs/buildstream/bin/python"
    cat "$root/other/venvs/buildstream/pipx_metadata.json"
    readlink "$root/external/bst"
}

snapshot_other > "$root/other-before"
assert_missing blocked
inventory "$suite/bin/python" > "$root/before"
cp "$suite/pipx_metadata.json" "$root/metadata"
if "$installer" --plugins "$root/bad" > "$root/log" 2>&1; then exit 1; fi
grep -Ei 'ResolutionImpossible|conflicting dependencies|No solution found' "$root/log"
if "$installer" --plugins "$root/pins" --constraints "$root/extra-conflict" --dry-run; then exit 1; fi
if "$installer" --plugins "$root/pins" --constraints "$root/conflict"; then exit 1; fi
profile=(--plugins "$root/pins" --constraints "$root/constraints")
"$installer" "${profile[@]}" --dry-run
inventory "$suite/bin/python" | diff -u "$root/before" -
cmp "$root/metadata" "$suite/pipx_metadata.json"
"$installer" "${profile[@]}"
if [[ ${PIPX_DEFAULT_BACKEND:-} == uv ]]; then
    "$suite/bin/python" -I - <<'PY'
import importlib.util, json, sys
from pathlib import Path
assert json.loads((Path(sys.prefix) / "pipx_metadata.json").read_text())["backend"] == "uv"
assert importlib.util.find_spec("pip") is None
PY
fi
cp "$suite/pipx_metadata.json" "$root/metadata"
if "$installer" --plugins "$root/bad" > "$root/log" 2>&1; then exit 1; fi
cmp "$root/metadata" "$suite/pipx_metadata.json"
"${probe[@]}" --plugins "$root/pins" > "$root/ready.json"
BST_TOOLS_BST="$root/external/bst" assert_missing ok
snapshot_other | diff -u "$root/other-before" -
cd "$root/project"
bst-snapshot demo.bst -o snapshot.json
bst-trace -o run.jsonl demo.bst
bst-usage run.jsonl --snapshot snapshot.json --json > usage.json
bst-artifact-files demo.bst --path message --json > artifact.json
python - <<'PY'
import json
from pathlib import Path
assert json.loads(Path("../ready.json").read_text())["versions"]["plugin.bst-demo-fixture"] == "1.0"
snapshot = json.loads(Path("snapshot.json").read_text())
usage = json.loads(Path("usage.json").read_text())
assert usage["compatibility"]["status"] == "matching", usage
assert usage["context"]["plugins_sha256"] == snapshot["metadata"]["plugins_sha256"]
assert json.loads(Path("artifact.json").read_text())["preview"]["text"] == "plugin loaded\n"
PY

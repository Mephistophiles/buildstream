#!/usr/bin/env bash
# Run with network disabled and a prepared wheelhouse including the demo plugin.
set -euo pipefail
house=$1
root=$(mktemp -d)
trap 'rm -rf -- "$root"' EXIT
export PIPX_HOME="$root/home" PIPX_BIN_DIR="$root/bin" PIPX_MAN_DIR="$root/man"
export XDG_DATA_HOME="$root/data" XDG_CONFIG_HOME="$root/config" XDG_CACHE_HOME="$root/cache"
REAL_PIPX=$(command -v pipx)
export REAL_PIPX
export PATH="$PIPX_BIN_DIR:$PATH"
unset PYTHONPATH BST_TOOLS_BST
script=./contrib/install-bst-tools.sh
suite="$PIPX_HOME/venvs/bst-tools"
mkdir "$PIPX_BIN_DIR"
ln -s /bin/false "$PIPX_BIN_DIR/unrelated"
echo 'bst-demo-fixture==1.0' > "$root/pins"
echo 'BuildStream>=2.8,<2.9' > "$root/limits"
cat > "$PIPX_BIN_DIR/pipx" <<'EOF'
#!/usr/bin/env bash
if [[ $1 == "${FAIL_AT:-}" && $* != *bst_tools_strace* ]]; then
    echo "$1" > "$(dirname "$0")/failed"
    exit 47
fi
if [[ ${FAIL_AT:-} == drift && $1 == runpip ]]; then
    "$REAL_PIPX" "$@" || exit 1
    # Simulate a compatible but unplanned version after the backend check.
    [[ $PIPX_HOME == */.bst-tools-installer/stage ]] || exit 1
    sed -i 's/^Version: .*/Version: 0.99/' "$PIPX_HOME"/venvs/bst-tools/lib/python*/site-packages/pyelftools-*.dist-info/METADATA
    exit $?
fi
exec "$REAL_PIPX" "$@"
EOF
chmod +x "$PIPX_BIN_DIR/pipx"
native=(--system-strace)
if [[ -n ${BST_TOOLS_STRACE_WHEEL:-} ]]; then native=(--private-strace); fi
"$script" --wheelhouse "$house" --headless "${native[@]}" --plugins "$root/pins" --constraints "$root/limits"
unset BST_TOOLS_STRACE_WHEEL BST_TOOLS_STRACE_SHA256
verify_active() {
    "$PIPX_BIN_DIR/bst-print" --help >/dev/null
    "$PIPX_BIN_DIR/bst-doctor" --plugins "$root/pins" --check >/dev/null
    test "$PIPX_BIN_DIR/bst-print" -ef "$suite/bin/bst-print"
    test "$(readlink "$PIPX_BIN_DIR/unrelated")" = /bin/false
    cmp "$root/limits" "$suite/.bst-tools-constraints"
    if grep -F '.bst-tools-installer/stage' "$suite/pipx_metadata.json" "$suite/bin/bst-print"; then exit 1; fi
    "$suite/bin/python" -I -c 'from importlib.metadata import version; assert version("bst-demo-fixture") == "1.0"'
}
verify_active
cp "$suite/pipx_metadata.json" "$root/before"
"$script" --plugins "$root/pins" --wheelhouse "$house" --dry-run
cmp "$root/before" "$suite/pipx_metadata.json"
verify_active
for failure in inject runpip; do
    if FAIL_AT=$failure "$script" --plugins "$root/pins" --wheelhouse "$house"; then exit 1; fi
    test "$(cat "$PIPX_BIN_DIR/failed")" = "$failure"
    cmp "$root/before" "$suite/pipx_metadata.json"
    verify_active
done
if FAIL_AT=drift "$script" --plugins "$root/pins" --wheelhouse "$house" > "$root/drift" 2>&1; then exit 1; fi
grep -q 'Candidate differs from resolution for pyelftools' "$root/drift" || { cat "$root/drift"; exit 1; }
cmp "$root/before" "$suite/pipx_metadata.json"
verify_active
bad="$root/bst_tools_strace-6.13-py3-none-linux_x86_64.whl"
echo broken > "$bad"
if BST_TOOLS_STRACE_WHEEL="$bad" BST_TOOLS_STRACE_SHA256=$(printf '%064d' 0) \
    "$script" --force --private-strace --wheelhouse "$house" > "$root/error" 2>&1; then exit 1; fi
grep -q 'wrong or missing trusted SHA-256' -i "$root/error" || { cat "$root/error"; exit 1; }
cmp "$root/before" "$suite/pipx_metadata.json"
verify_active
"$script" --force --wheelhouse "$house"
verify_active
if [[ ${native[0]} == --private-strace ]]; then
    "$suite/bin/python" -I -c 'from bst_tools.tree.trace_host import bundled_strace; assert bundled_strace()'
fi
"$script" --force --wheelhouse "$house" --system-strace
verify_active
"$suite/bin/python" -I -c 'from bst_tools.tree.trace_host import bundled_strace; assert bundled_strace() is None'
# Fail the separate history installation without touching the committed suite.
if UV_OFFLINE=1 UV_NO_INDEX=1 UV_FIND_LINKS="$root/empty" PIP_NO_INDEX=1 PIP_CONFIG_FILE=/dev/null PIP_FIND_LINKS="$root/empty" \
    "$script" --provenance > "$root/provenance.log" 2>&1; then exit 1; fi
grep -q 'Suite is active' "$root/provenance.log"
"$script" --recover
verify_active
pipx uninstall bst-tools
test ! -e "$suite"
test ! -L "$PIPX_BIN_DIR/bst-print"
test "$(readlink "$PIPX_BIN_DIR/unrelated")" = /bin/false

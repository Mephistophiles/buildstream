#!/usr/bin/env bash
# Install the checkout as one pipx package. Never uninstall an existing suite.
set -euo pipefail

usage() {
    cat <<'HELP'
Usage: install-bst-tools.sh [--headless] [--trace|--no-trace] [--system-strace] [--provenance] [--force] [--migrate]
       install-bst-tools.sh --rollback

  --headless    Install CAS and ELF support without the TUI on a fresh install.
  --trace       Include live tracing (default on Linux).
  --no-trace    Omit live tracing on a fresh install.
  --system-strace  Skip the private strace wheel. Use the existing sandbox or host tool.
  --provenance  Also install the separate private YAML history backend.
  --force       Update bst-tools from this checkout.
  --migrate     Switch links from the legacy bst-cas environment, keeping it for rollback.
  --rollback    Switch links back to a retained complete bst-cas installation.

Requires pipx and Python 3.10+ (select with PIPX_DEFAULT_PYTHON).
Run pipx uninstall bst-tools to remove the new environment.
HELP
}

suite=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/bst-tools" && pwd)
mode=install
extras=cas,elf
tui=,tui
trace=''
if [[ $(uname -s) == Linux ]]; then trace=,trace; fi
bundle=true
provenance=false
force=()
for arg in "$@"; do
    case "$arg" in
        --headless) tui='' ;;
        --trace) trace=,trace ;;
        --no-trace) trace='' ;;
        --system-strace) bundle=false ;;
        --provenance) provenance=true ;;
        --force) force=(--force) ;;
        --migrate) mode=migrate; force=(--force) ;;
        --rollback) [[ $# == 1 ]] || { usage >&2; exit 2; }; mode=rollback ;;
        -h|--help) usage; exit 0 ;;
        *) printf 'Unknown option: %s\n' "$arg" >&2; usage >&2; exit 2 ;;
    esac
done
command -v pipx >/dev/null || { echo 'pipx is required.' >&2; exit 1; }
venvs=$(pipx environment --value PIPX_LOCAL_VENVS)
bin=$(pipx environment --value PIPX_BIN_DIR)
if [[ $mode == install && -L "$bin/bst-cas" && "$bin/bst-cas" -ef "$venvs/bst-cas/bin/bst-cas" ]]; then
    echo 'Found the legacy bst-cas environment. Use --migrate to retain it and switch links.' >&2
    exit 2
fi
if [[ $mode != rollback ]]; then
    # Ask pipx to stage its links privately. Even --force must not take over
    # unrelated commands, or expose a half-installed suite during migration.
    stage=$(mktemp -d)
    trap 'rm -rf -- "$stage"' EXIT
    PIPX_BIN_DIR="$stage" pipx install "${force[@]}" "$suite[$extras$tui$trace]"
    if [[ -n $trace ]] && "$bundle"; then
        wheel=$("$venvs/bst-tools/bin/python" -I "$suite/build_strace.py" "$venvs/../bst-tools-wheels") || {
            echo "Cannot build private strace. Supply BST_TOOLS_STRACE_WHEEL or rerun with --system-strace." >&2
            exit 1
        }
        PIPX_BIN_DIR="$stage" pipx inject --force bst-tools "$wheel"
    fi
    pipx runpip bst-tools check
fi
"$venvs/bst-tools/bin/python" -I "$suite/pipx_links.py" "$venvs" "$bin" "$mode"
if "$provenance"; then
    "$suite/install-provenance.sh"
fi

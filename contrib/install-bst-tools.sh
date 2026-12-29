#!/usr/bin/env bash
# Install the checkout as one pipx package. Never uninstall an existing suite.
set -euo pipefail

usage() {
    cat <<'HELP'
Usage: install-bst-tools.sh [--headless] [--trace|--no-trace] [--system-strace] [--provenance] [--force] [--migrate]
       [--plugins FILE [--constraints FILE] [--dry-run]]
       install-bst-tools.sh --rollback

  --headless    Install CAS and ELF support without the TUI on a fresh install.
  --trace       Include live tracing (default on Linux).
  --no-trace    Omit live tracing on a fresh install.
  --system-strace  Skip the private strace wheel. Use the existing sandbox or host tool.
  --provenance  Also install the separate private YAML history backend.
  --plugins FILE  Inject selected package==version pins into bst-tools only.
                 On an existing install, omit --force to update plugins alone.
  --constraints FILE  Additional package constraints for the selected profile.
  --dry-run     Resolve the plugin profile without changing the installation.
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
plugins=''
constraints=()
preview=false
argc=$#
while (( $# )); do
    arg=$1
    shift
    case "$arg" in
        --plugins|--constraints)
            [[ $# -gt 0 && -n $1 && $1 != --* ]] || { usage >&2; exit 2; }
            if [[ $arg == --plugins ]]; then plugins=$1; else constraints=("--constraints=$1"); fi
            shift ;;
        --dry-run) preview=true ;;
        --headless) tui='' ;;
        --trace) trace=,trace ;;
        --no-trace) trace='' ;;
        --system-strace) bundle=false ;;
        --provenance) provenance=true ;;
        --force) force=(--force) ;;
        --migrate) mode=migrate; force=(--force) ;;
        --rollback) [[ $argc == 1 ]] || { usage >&2; exit 2; }; mode=rollback ;;
        -h|--help) usage; exit 0 ;;
        *) printf 'Unknown option: %s\n' "$arg" >&2; usage >&2; exit 2 ;;
    esac
done
if [[ -z $plugins ]] && { "$preview" || (( ${#constraints[@]} )); }; then
    echo '--dry-run and --constraints require --plugins FILE' >&2
    exit 2
fi
if [[ -n $plugins && -z $trace ]]; then
    echo 'Plugin profiles require --trace in the bst-tools environment.' >&2
    exit 2
fi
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
    spec="$suite[$extras$tui$trace]"
    plugins_only=false
    pip_env=()
    if [[ -n $plugins ]]; then
        python="$venvs/bst-tools/bin/python"
        resolve=()
        if [[ -x $python && ${#force[@]} == 0 ]]; then
            plugins_only=true
            if "$provenance" || ! "$bundle" || [[ -z $tui ]]; then
                echo 'Use --force for suite installation flags, or specify only the plugin profile.' >&2
                exit 2
            fi
        else
            if [[ ! -x $python ]]; then python=$(pipx environment --value PIPX_DEFAULT_PYTHON); fi
            resolve=("--suite=$spec")
        fi
        "$python" -I "$suite/install_plugins.py" "$stage" "$plugins" "${constraints[@]}" "${resolve[@]}"
        if "$preview"; then echo 'Preview only. No installation changes made.'; exit 0; fi
        pip_env=("PIP_CONSTRAINT=${PIP_CONSTRAINT:+$PIP_CONSTRAINT }$stage/constraints.txt")
    fi
    if ! "$plugins_only"; then
        PIPX_BIN_DIR="$stage" env "${pip_env[@]}" pipx install "${force[@]}" "$spec"
    fi
    if [[ -n $trace ]] && "$bundle" && ! "$plugins_only"; then
        wheel=$("$venvs/bst-tools/bin/python" -I "$suite/build_strace.py" "$venvs/../bst-tools-wheels") || {
            echo "Cannot build private strace. Supply BST_TOOLS_STRACE_WHEEL or rerun with --system-strace." >&2
            exit 1
        }
        PIPX_BIN_DIR="$stage" pipx inject --force bst-tools "$wheel"
    fi
    if [[ -n $plugins ]]; then
        pins=()
        while IFS= read -r pin; do pins+=("$pin"); done < "$stage/plugins.txt"
        PIPX_BIN_DIR="$stage" env "${pip_env[@]}" pipx inject --force bst-tools "${pins[@]}"
    fi
    pipx runpip bst-tools check
    if "$plugins_only"; then exit 0; fi
fi
"$venvs/bst-tools/bin/python" -I "$suite/pipx_links.py" "$venvs" "$bin" "$mode"
if "$provenance"; then
    "$suite/install-provenance.sh"
fi

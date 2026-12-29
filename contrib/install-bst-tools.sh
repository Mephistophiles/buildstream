#!/usr/bin/env bash
# Keep the public installer usable before bst-tools or its dependencies exist.
set -euo pipefail
suite=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/bst-tools" && pwd)
exec "${PIPX_DEFAULT_PYTHON:-python3}" -I "$suite/install_suite.py" "$@"

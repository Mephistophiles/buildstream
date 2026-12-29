#
#  Licensed under the Apache License, Version 2.0 (the "License");
#  you may not use this file except in compliance with the License.
#  You may obtain a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
#  Unless required by applicable law or agreed to in writing, software
#  distributed under the License is distributed on an "AS IS" BASIS,
#  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#  See the License for the specific language governing permissions and
#  limitations under the License.
#
"""Select the executable for one live public BuildStream CLI operation."""

import os
import shutil
import sys
import sysconfig
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class BstRuntime:
    executable: str
    source: str


def _private_bst():
    # pipx keeps dependency scripts inside the venv. Do not follow a symlink
    # to the base interpreter or treat a system scripts directory as private.
    if sys.prefix == sys.base_prefix:
        return None
    candidate = Path(sysconfig.get_path("scripts")) / "bst"
    if candidate.is_file() and os.access(candidate, os.X_OK):
        return str(candidate)
    return None


def resolve_bst():
    """Freeze a single executable path. Never retry a failed invocation."""
    choice = os.environ.get("BST_TOOLS_BST", "auto")
    if choice not in ("auto", "private"):
        executable = shutil.which(choice)
        if not executable:
            raise ValueError(
                "BST_TOOLS_BST must name an executable, 'private' or 'auto'"
            )
        return BstRuntime(os.path.abspath(executable), "explicit")
    if choice == "auto":
        executable = shutil.which("bst")
        if executable:
            return BstRuntime(os.path.abspath(executable), "PATH")
    private = _private_bst()
    if private:
        return BstRuntime(private, "private")
    if choice == "private":
        raise ValueError(
            "BST_TOOLS_BST=private requires bst in the bst-tools virtual environment"
        )
    raise ValueError(
        "bst is missing from PATH and the bst-tools environment. Install bst-tools[trace] or set BST_TOOLS_BST."
    )

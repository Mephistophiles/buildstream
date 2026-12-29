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
"""Collect context at capture time without importing any project plugin."""

import re
import sysconfig
from importlib.metadata import distributions
from pathlib import Path

from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError

from .trace_context import fingerprint


def plugin_digest(executable=None):
    """Only describe this interpreter's plugin distributions for its own bst."""
    try:
        if executable is not None and not (Path(sysconfig.get_path("scripts")) / "bst").samefile(executable):
            return None
        plugins = []
        for dist in distributions():
            entries = sorted(
                (ep.group, ep.name, ep.value) for ep in dist.entry_points if ep.group.startswith("buildstream.plugins.")
            )
            if entries:
                name, version = dist.metadata["Name"], dist.version
                if not name or not version:
                    return None
                plugins.append((re.sub(r"[-_.]+", "-", name).lower(), version, entries))
        return fingerprint(sorted(plugins))
    except (OSError, KeyError, TypeError, ValueError):
        return None


def project_name(directory):
    # bst show has no project-name field. Only trust a literal root name.
    start = Path(directory or ".").resolve()
    for parent in (start, *start.parents):
        try:
            with (parent / "project.conf").open(encoding="utf-8") as stream:
                config = YAML(typ="safe").load(stream)
        except FileNotFoundError:
            continue
        except (OSError, YAMLError, ValueError):
            return None
        name = config.get("name") if isinstance(config, dict) else None
        return name if isinstance(name, str) and name.strip() else None
    return None

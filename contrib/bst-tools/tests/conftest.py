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
"""Helpers for tests with injected command runners."""

import pytest


@pytest.fixture
def stub_bst(tmp_path_factory, monkeypatch):
    """Provide an executable for resolution without requiring BuildStream."""
    path = tmp_path_factory.mktemp("bin") / "fake bst"
    path.write_text("#!/bin/sh\nexit 91\n")
    path.chmod(0o700)
    monkeypatch.setenv("BST_TOOLS_BST", str(path))
    return str(path)

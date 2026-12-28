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
"""Parse every help example using the installed command, without invoking its handler."""

import shlex
from importlib.metadata import distribution

import pytest

from bst_tools.core import cli
from bst_tools.core.examples import EXAMPLES


def test_help_examples(monkeypatch, capsys):
    scripts = {ep.name: ep for ep in distribution("bst-tools").entry_points if ep.group == "console_scripts"}
    assert scripts.keys() == EXAMPLES.keys()
    original = cli.argument_parser
    parsers = {}

    def capture(prog, **kwargs):
        parsers[prog] = original(prog, **kwargs)
        return parsers[prog]

    monkeypatch.setattr(cli, "argument_parser", capture)
    for name, script in scripts.items():
        with pytest.raises(SystemExit) as result:
            script.load()(["--help"])
        assert result.value.code == 0
        help_text = capsys.readouterr().out
        for purpose, args in EXAMPLES[name]:
            assert f"# {purpose}\n  {name} {args}" in help_text
            parsers[name].parse_args(shlex.split(args))

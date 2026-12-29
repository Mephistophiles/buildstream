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
import json
from pathlib import Path

import pytest

from bst_tools.cas.config import cas_directory
from bst_tools.cas.cli import main


@pytest.fixture
def configuration(tmp_path, monkeypatch):
    monkeypatch.delenv('BST_CAS_DIRECTORY', raising=False)
    monkeypatch.delenv('BST_CAS_INDEX', raising=False)
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path))
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path / 'cache'))
    return tmp_path


def test_discovery_and_precedence(configuration, monkeypatch):
    root = configuration
    assert cas_directory() == str(root / 'cache/buildstream/cas')
    (root / 'buildstream.conf').write_text('cachedir: ${XDG_CACHE_HOME}/custom\n')
    assert cas_directory() == str(root / 'cache/custom/cas')
    (root / 'buildstream2.conf').write_text('cachedir: $XDG_CONFIG_HOME/new\n')
    assert cas_directory() == str(root / 'new/cas')
    monkeypatch.setenv('BST_CAS_DIRECTORY', str(root / 'env'))
    assert cas_directory() == str(root / 'env')
    assert cas_directory(str(root / 'explicit')) == str(root / 'explicit')


@pytest.mark.parametrize('value', ['[]', 'cachedir: []', 'cachedir: relative', 'cachedir: null', '[broken'])
def test_bad_config(configuration, value):
    (configuration / 'buildstream2.conf').write_text(value)
    with pytest.raises(ValueError):
        cas_directory()


def test_empty_xdg_defaults(configuration, monkeypatch):
    monkeypatch.setenv('XDG_CACHE_HOME', '')
    (configuration / 'buildstream2.conf').write_text('cachedir: $XDG_CACHE_HOME\n')
    assert cas_directory() == str(Path.home() / '.cache/cas')


@pytest.mark.parametrize("tool", ["blame", "grep", "elf", "grep-sources"])
def test_alias_discovery_and_argument_boundaries(configuration, monkeypatch, tool):
    import os
    from importlib import import_module

    monkeypatch.setattr("subprocess.Popen", lambda *a, **kw: pytest.fail("alias launched a subprocess"))
    target = import_module("bst_tools." + ("grep" if tool == "grep-sources" else tool) + ".cli")
    received = []
    monkeypatch.setattr(target, "execute", lambda args: received.append(args) or 130)
    before = dict(os.environ)
    db = str(configuration / "db")
    args = ["--json", "--cas-index", db, tool, "--deps", "run", "--", "-dash with spaces", "product.bst"]
    if tool == "elf":
        args = ["--json", "--cas-index", db, tool, "product.bst", "--path", "/path with spaces", "--deps", "run"]
    assert main(args) == 130
    (request,) = received
    assert request.cas_directory == str(configuration / "cache/buildstream/cas")
    assert request.cas_index == db and request.deps == "run"
    assert request.format == ("json" if tool == "elf" else "jsonl")
    assert request.targets == ["product.bst"]
    if tool == "elf":
        assert request.path == ["/path with spaces"]
    elif tool == "blame":
        assert request.path == "-dash with spaces"
    else:
        assert request.pattern == "-dash with spaces"
        assert request.area == ("cached-sources" if tool == "grep-sources" else "artifacts")
    assert dict(os.environ) == before


def test_discovered_cache_with_real_index(configuration, capsys):
    (configuration / 'cache/buildstream/cas/objects').mkdir(parents=True)
    assert main(['stats', '--json']) == 0
    assert json.loads(capsys.readouterr().out)['query'] == 'stats'


def test_alias_help_and_invalid_usage_without_sibling_programs(configuration, monkeypatch, capsys):
    monkeypatch.setenv("PATH", str(configuration))
    for command in ("blame", "elf", "grep", "grep-sources"):
        assert main([command, "--help"]) == 0
        assert "--cas-directory" in capsys.readouterr().out
        assert main([command, "--no-such-option"]) == 2
        assert "usage:" in capsys.readouterr().err


def test_filename_search_text_json_and_no_match(cas, database, capsys):
    from bst_tools.cas.index import Index
    library = cas.tree(files=[('libanswer.so', cas.put(b'ELF fixture'), False)])
    root = cas.tree(directories=[('lib', library)])
    with Index(cas.directory, database) as index:
        index.tree(root)
    args = ['--cas-directory', str(cas.directory), '--cas-index', str(database)]
    assert main([*args, 'find', 'libanswer.so']) == 0
    text = capsys.readouterr().out
    assert '/lib/libanswer.so' in text and 'tree: ' + root in text
    assert main([*args, 'find', 'libanswer*', '--json']) == 0
    assert json.loads(capsys.readouterr().out)['entries'][0]['path'] == '/lib/libanswer.so'
    assert main([*args, 'find', 'lib/libanswer.so']) == 0
    capsys.readouterr()
    assert main([*args, 'find', 'absent']) == 1
    assert 'bst-cas find NAME TARGET.bst' in capsys.readouterr().out


def test_stats_displays_actual_paths_and_index_scope(cas, database, capsys):
    assert main(['--cas-directory', str(cas.directory), '--cas-index', str(database), 'stats']) == 0
    text = capsys.readouterr().out
    assert str(cas.directory) in text and str(database) in text
    assert 'Indexed trees: 0' in text and 'not all objects' in text


def test_project_find_options_and_override_precedence(configuration, monkeypatch):
    monkeypatch.setattr("subprocess.Popen", lambda *a, **kw: pytest.fail("find launched a subprocess"))
    from bst_tools.blame import cli as blame

    received = []
    monkeypatch.setattr(blame, "execute", lambda args: received.append(args) or 1)
    monkeypatch.setenv("BST_CAS_DIRECTORY", str(configuration / "other"))
    args = ["--cas-directory", "/first", "--cas-index", "/db1", "find", "libc++.so", "product.bst",
            "--json", "--deps", "run", "-C", "/project", "--option", "arch", "arm64", "-o", "debug", "true",
            "--cas-directory", "/second", "--cas-index", "/db2"]
    assert main(args) == 1
    (request,) = received
    assert request.cas_directory == "/second" and request.cas_index == "/db2"
    assert request.glob and request.path == "*/libc++.so" and request.targets == ["product.bst"]
    assert request.format == "jsonl" and request.deps == "run" and request.directory == "/project"
    assert request.option == [["arch", "arm64"], ["debug", "true"]]
    assert main(["--cas-directory", "/first", "blame", "--cas-directory", "/last", "x", "product.bst"]) == 1
    assert received[-1].cas_directory == "/last"


def test_empty_index_help_and_text_errors(cas, database, capsys):
    args = ['--cas-directory', str(cas.directory), '--cas-index', str(database)]
    assert main([*args, 'find', 'libc++.so']) == 1
    assert 'previously indexed metadata' in capsys.readouterr().out
    assert main([*args, 'find', '../lib']) == 2
    output = capsys.readouterr()
    assert not output.out and 'bst-cas:' in output.err


def test_find_distinguishes_streams_and_index_documents(cas, database, capsys):
    args = ["--cas-directory", str(cas.directory), "--cas-index", str(database)]
    assert main([*args, "find", "absent", "--format", "json"]) == 1
    assert json.loads(capsys.readouterr().out)["scope"] == "indexed-metadata-only"
    assert main(["--format", "json", "stats", *args]) == 0
    assert json.loads(capsys.readouterr().out)["index_path"] == str(database)
    assert main([*args, "find", "absent", "--format", "jsonl"]) == 2
    assert "--format json" in capsys.readouterr().err
    assert main([*args, "find", "name", "target.bst", "--digest", "key"]) == 2
    assert "--digest" in capsys.readouterr().err
    assert main([*args, "grep", "--checkout", "pattern", "target.bst"]) == 2
    assert "--checkout" in capsys.readouterr().err


def test_index_contracts(cas, database, tmp_path, capsys):
    from jsonschema import Draft202012Validator
    from bst_tree import api

    tree = cas.tree(files=[("file", cas.put(b"data"), False)])
    refs = tmp_path / "refs"
    refs.mkdir()
    args = ["--json", "--cas-directory", str(cas.directory), "--cas-index", str(database)]
    for mode, options in [
        ("index", [tree]), ("find", ["file"]), ("stats", []),
        ("index-cache", ["--refs-directory", str(refs)]), ("prune", []),
    ]:
        assert main([*args, mode, *options]) == 0
        data = json.loads(capsys.readouterr().out)
        validator = Draft202012Validator(api.report_schema("bst-cas", mode=mode))
        validator.validate(data)
        assert not validator.is_valid(dict(data, query="other"))
    (refs / "broken").write_bytes(b"bad")
    assert main([*args, "index-cache", "--refs-directory", str(refs)]) == 2
    partial = json.loads(capsys.readouterr().out)
    assert partial["complete"] is False
    Draft202012Validator(api.report_schema("bst-cas", mode="index-cache")).validate(partial)

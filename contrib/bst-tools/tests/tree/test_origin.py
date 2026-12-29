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
import importlib.util
import json
from pathlib import Path
import pytest
from bst_tools.tree.origin import main
from bst_tools.tree.origin import select, validate_report


def report():
    def entry(path, raw, value, refs=()):
        return {
            "path": path,
            "raw": raw,
            "value": value,
            "value_available": True,
            "origin": {"file": "config.yml", "line": 2, "column": 3, "synthetic": False},
            "references": [{"variable": name, "path": "/vars/" + name} for name in refs],
        }

    return {
        "format_version": 1,
        "query": "input-provenance",
        "elements": [
            {
                "element": "app.bst",
                "notes": [],
                "entries": [
                    entry("/env/CFLAGS", "%{flags}", "-O3 -g", ["flags"]),
                    entry("/vars/flags", "%{optimization} -g", "-O3 -g", ["optimization"]),
                    entry("/vars/optimization", "-O3", "-O3"),
                    entry("/config/build-commands/0", "echo %{flags}", "echo -O3 -g", ["flags"]),
                ],
            }
        ],
    }


def test_origin_follows_refs_and_preserves_selected_paths(tmp_path, capsys):
    data = report()
    path = tmp_path / "origins.json"
    path.write_text(json.dumps(data))
    assert main(["--from-report", str(path), "--path", "/env/CFLAGS", "--format", "json"]) == 0
    result = json.loads(capsys.readouterr().out)["elements"][0]["entries"]
    assert [e["path"] for e in result] == ["/env/CFLAGS", "/vars/flags", "/vars/optimization"]
    assert [e["selected"] for e in result] == [True, False, False]
    assert main(["app.bst", "--from-report", str(path), "--path", "/env", "--no-follow"]) == 0
    text = capsys.readouterr().out
    assert "/env/CFLAGS" in text and "config.yml:2:3" in text and "/vars/optimization" not in text
    assert main(["--from-report", str(path), "--path", "/unknown"]) == 2
    assert not capsys.readouterr().out


def test_report_validation_and_missing_reference():
    data = report()
    data["elements"][0]["entries"].pop(1)
    selected = select(validate_report(data), paths=["/env"])
    assert selected["elements"][0]["unavailable_references"] == [{"variable": "flags", "path": "/vars/flags"}]
    for path in ["env/CFLAGS", "/env/~bad"]:
        with pytest.raises(ValueError):
            select(data, paths=[path])
    for version in (True, 1.0, 2):
        with pytest.raises(ValueError):
            validate_report(dict(data, format_version=version))
    with pytest.raises(ValueError):
        select(data, element="missing")


def test_history_is_explicit_and_saved_reports_keep_definition_evidence(tmp_path, capsys):
    data = report()
    entry = data["elements"][0]["entries"][2]
    entry["history"] = [
        {
            "raw": "-O2",
            "origin": {"file": "project.conf", "line": 3, "column": 2},
            "operation": "define",
            "state": "overridden",
        },
        {
            "raw": "-O3",
            "origin": entry["origin"],
            "operation": "define",
            "state": "effective",
            "conditions": [{"expression": "debug", "origin": entry["origin"]}],
        },
    ]
    data["elements"][0]["history_available"] = True
    path = tmp_path / "history.json"
    path.write_text(json.dumps(data))
    args = ["--from-report", str(path), "--path", "/vars/optimization"]
    assert main([*args, "--history"]) == 0
    text = capsys.readouterr().out
    assert "overridden" in text and "effective" in text and "[if debug]" in text and "project.conf:3:2" in text
    assert main([*args, "--format", "json"]) == 0
    assert "history" not in json.loads(capsys.readouterr().out)["elements"][0]["entries"][0]
    data["elements"][0].pop("history_available")
    path.write_text(json.dumps(data))
    assert main([*args, "--history"]) == 2
    assert "History unavailable" in capsys.readouterr().err


def test_backend_requires_fork_and_does_not_guess(monkeypatch, capsys, stub_bst):
    from bst_tools.core.process import Execution

    monkeypatch.setattr(
        "bst_tools.core.process.CommandRunner.__call__",
        lambda *args, **kwargs: Execution(2, "", "No such option: --provenance"),
    )
    assert main(["app.bst", "--path", "/env/CFLAGS", "--format", "json"]) == 2
    result = capsys.readouterr()
    assert not result.out and "install-bst-tools.sh --provenance" in result.err


def test_native_serializer_preserves_real_and_synthetic_locations(tmp_path):
    pytest.importorskip("buildstream")
    from buildstream import _yaml
    from buildstream.node import Node

    core = Path(__file__).resolve().parents[4] / "src/buildstream/_input_provenance.py"
    spec = importlib.util.spec_from_file_location("buildstream._input_provenance", core)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    path = tmp_path / "input.yml"
    path.write_text('flags: "%{optimization} -g"\noptimization: -O3\n')
    node = _yaml.load(str(path), path.name)
    commands = ["\n", "42", "true", "echo\n"]
    result = module.build_report(
        "app",
        {
            "vars": node,
            "env": Node.from_dict({"CFLAGS": "%{flags}"}),
            "config": Node.from_dict({"commands": commands}),
        },
        {
            "vars": {"flags": "-O3 -g", "optimization": "-O3"},
            "env": {"CFLAGS": "-O3 -g"},
            "config": {"commands": commands},
        },
    )
    assert json.loads(json.dumps(result))["resolved_inputs"]["config"]["commands"] == commands
    from ruamel.yaml import YAML

    displayed = YAML(typ="safe").load(_yaml.roundtrip_dump_string(Node.from_dict({"commands": commands})))
    assert displayed["commands"] != commands  # Reproduces the lossy public YAML display.
    entries = {e["path"]: e for e in result["entries"]}
    assert entries["/vars/flags"]["raw"] == "%{optimization} -g"
    assert entries["/vars/flags"]["value"] == "-O3 -g"
    assert entries["/vars/flags"]["origin"]["line"] == 1
    assert entries["/vars/flags"]["origin"]["file"] == str(path)
    assert entries["/env/CFLAGS"]["origin"]["synthetic"] and entries["/env/CFLAGS"]["origin"]["file"] is None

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
import io
import json
import shutil
import subprocess
import tarfile

import pytest
from bst_tools.elf.archive import scan
from bst_tools.elf.cli import main


def build_archives(tmp_path):
    assert shutil.which("cc"), "C compiler required for ELF tests"
    source = tmp_path / "source.c"
    source.write_text("int answer(void) { return 42; }\n")
    library = tmp_path / "libanswer.so"
    subprocess.run(
        ["cc", "-shared", "-nostdlib", "-fPIC", "-Wl,-soname,libanswer.so", "-o", str(library), str(source)],
        check=True,
    )
    source.write_text("extern int answer(void); int entry(void) { return answer(); }\n")
    app = tmp_path / "app"
    subprocess.run(
        [
            "cc",
            "-shared",
            "-nostdlib",
            "-fPIC",
            str(source),
            "-L" + str(tmp_path),
            "-Wl,--no-as-needed",
            "-lanswer",
            "-Wl,-rpath,$ORIGIN/../lib",
            "-o",
            str(app),
        ],
        check=True,
    )
    archives = []
    for owner, file, arcname in [("app", app, "bin/app"), ("runtime", library, "lib/libanswer.so")]:
        archive = tmp_path / (owner + ".tar")
        with tarfile.open(archive, "w") as bundle:
            bundle.add(file, arcname=arcname)
        archives += ["--archive", owner, str(archive)]
    return archives


def test_real_elf_offline_cli_and_missing_provider(tmp_path, capsys):
    from jsonschema import Draft202012Validator
    from bst_tree import api

    validator = Draft202012Validator(api.report_schema("bst-elf"))
    args = build_archives(tmp_path)
    assert main([*args, "--path", "/bin/app", "--json", "--check"]) == 0
    report = json.loads(capsys.readouterr().out)
    validator.validate(report)
    assert report["coverage"]["complete"] and len(report["files"]) == 2
    app = next(f for f in report["files"] if f["owner"] == "app")
    assert app["elf"]["needed"] == ["libanswer.so"]
    assert app["elf"]["runpath"] == ["$ORIGIN/../lib"]
    assert app["elf"]["machine"].startswith("EM_") and app["sha256"]
    assert main([*args[:3], "--path", "/bin/app", "--json", "--check"]) == 1
    report = json.loads(capsys.readouterr().out)
    validator.validate(report)
    assert report["findings"][0]["status"] == "missing"
    assert main([*args, "--path", "/bin/app", "--expect-machine", "EM_UNKNOWN", "--check"]) == 1
    assert "Unexpected architecture" in capsys.readouterr().out


def test_malformed_archive_and_elf_coverage(tmp_path, capsys):
    archive = tmp_path / "bad.tar"
    with tarfile.open(archive, "w") as bundle:
        info = tarfile.TarInfo("bad")
        data = b"\x7fELFbroken"
        info.size = len(data)
        bundle.addfile(info, io.BytesIO(data))
    assert main(["--archive", "bad", str(archive), "--json"]) == 2
    assert not json.loads(capsys.readouterr().out)["coverage"]["complete"]
    with tarfile.open(archive, "w") as bundle:
        bundle.addfile(tarfile.TarInfo("../escape"))
    with pytest.raises(ValueError):
        scan(archive, "bad")



def test_invalid_inputs_are_json_errors(tmp_path, capsys):
    assert main(["--json"]) == 2
    assert json.loads(capsys.readouterr().out)["complete"] is False
    assert main(["--archive", "x", "unused", "app.bst", "--json"]) == 2
    assert "cannot be combined" in json.loads(capsys.readouterr().out)["error"]


@pytest.mark.parametrize(
    'environment, expected',
    [('{}', []), ('LD_LIBRARY_PATH: ""', []),
     ('LD_LIBRARY_PATH: /opt/lib:/vendor/lib;/extra', ['/opt/lib', '/vendor/lib', '/extra']),
     ('LD_LIBRARY_PATH: ":/opt/lib:"', ['', '/opt/lib', ''])],
)
def test_project_library_path(environment, expected, monkeypatch, stub_bst):
    from bst_tools.elf.cli import project_library_path
    from bst_tools.core.project import Project

    project = Project('/project', [('arch', 'arm64')])
    def report(targets, fields, deps):
        assert targets == ['product.bst']
        assert fields == ('name', 'env') and deps == 'none'
        return [{'name': 'product.bst', 'env': environment}]
    monkeypatch.setattr(project, 'report', report)
    monkeypatch.setenv('LD_LIBRARY_PATH', '/host-only')
    assert project_library_path(project, ['product.bst']) == expected


@pytest.mark.parametrize('environment', ['[]', 'LD_LIBRARY_PATH: []', 'LD_LIBRARY_PATH: 42', '[broken'])
def test_invalid_project_environment(environment, monkeypatch, stub_bst):
    from bst_tools.elf.cli import project_library_path
    from bst_tools.core.project import Project

    project = Project()
    monkeypatch.setattr(project, 'report', lambda *a: [{'name': 'app', 'env': environment}])
    with pytest.raises(ValueError):
        project_library_path(project, ['app'])


def test_conflicting_target_environments(monkeypatch, stub_bst):
    from bst_tools.elf.cli import project_library_path
    from bst_tools.core.project import Project

    project = Project()
    monkeypatch.setattr(project, 'report', lambda *a: [
        {'name': 'a', 'env': 'LD_LIBRARY_PATH: /a'},
        {'name': 'b', 'env': 'LD_LIBRARY_PATH: /b'},
    ])
    with pytest.raises(ValueError, match='inspect them separately'):
        project_library_path(project, ['a', 'b'])


def test_live_config_library_path_resolves_real_elf(tmp_path, monkeypatch, capsys, stub_bst):
    from types import SimpleNamespace
    import bst_tools.elf.cli as cli
    from bst_tools.core.project import Project

    build_archives(tmp_path)
    # Move the provider away from both RUNPATH and the default search paths.
    archive = tmp_path / 'live.tar'
    with tarfile.open(archive, 'w') as bundle:
        bundle.add(tmp_path / 'app', arcname='bin/app')
        bundle.add(tmp_path / 'libanswer.so', arcname='vendor/lib/libanswer.so')
    graph = SimpleNamespace(
        selected={'product.bst'},
        nodes={'product.bst': {'kind': 'import', 'state': 'cached', 'full-key': 'key'}},
        paths=lambda owner: [[owner]],
    )
    monkeypatch.setattr(Project, 'graph', lambda *a: graph)
    def report(self, targets, fields, deps='none'):
        if fields == ('name', 'env'):
            return [{'name': 'product.bst', 'env': 'LD_LIBRARY_PATH: /vendor/lib'}]
        return [{'full-key': 'key', 'artifact-cas-digest': 'digest'}]
    monkeypatch.setattr(Project, 'report', report)
    class Runner:
        def __call__(self, argv, **kwargs):
            kwargs['stdout_file'].write(archive.read_bytes())
            return SimpleNamespace(returncode=0, timed_out=False, truncated=False)
        def cancel(self):
            pass
    monkeypatch.setattr(cli, 'CommandRunner', Runner)
    monkeypatch.setenv('LD_LIBRARY_PATH', '/host-only')
    assert main(['product.bst', '--path', '/bin/app', '--library-path', '/explicit', '--json', '--check']) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['profile']['library_path'] == ['/explicit', '/vendor/lib']
    assert not result['findings'] and result['coverage']['complete']
    # Offline input must not query BuildStream or inherit host/project paths.
    assert main(['--archive', 'product', str(archive), '--path', '/bin/app', '--json', '--check']) == 1
    assert json.loads(capsys.readouterr().out)['profile']['library_path'] == []


@pytest.mark.parametrize("case", ["missing", "resolved", "partial", "restricted"])
def test_sbom_reuses_one_inventory_and_matches_replay(tmp_path, capsys, monkeypatch, case):
    from bst_tools.core.archive import Archive
    from bst_tools.tree.sbom_cli import main as sbom

    build_archives(tmp_path)
    image = tmp_path / "image.tar"
    with tarfile.open(image, "w") as tar:
        tar.add(tmp_path / "app", arcname="bin/app")
        if case != "missing":
            tar.add(tmp_path / "libanswer.so", arcname="custom/answer.so.1")
            link = tarfile.TarInfo("custom/libanswer.so")
            link.type = tarfile.SYMTYPE
            link.linkname = "answer.so.1"
            tar.addfile(link)
        if case == "partial":
            bad = tarfile.TarInfo("bad")
            bad.size = 4
            tar.addfile(bad, io.BytesIO(b"\x7fELF"))
    profile = tmp_path / "loader.json"
    profile.write_text(json.dumps({"default_dirs": [], "inherit_rpath": False}))
    options = ["--profile", str(profile), "--library-path", "/custom"]
    if case == "restricted":
        options.extend(["--path", "/bin/app"])
    expected = 2 if case == "partial" else 0
    assert main(["--archive", "final", str(image), "--json", *options]) == expected
    saved = tmp_path / "elf.json"
    saved.write_text(capsys.readouterr().out)
    args = ["--image", str(image), "--format", "json"]
    assert sbom([*args, "--elf", str(saved)]) == 0
    replayed = json.loads(capsys.readouterr().out)
    scans = []
    original = Archive.scan

    def scan_once(self, **kwargs):
        scans.append(self.path)
        return original(self, **kwargs)

    monkeypatch.setattr(Archive, "scan", scan_once)
    assert sbom([*args, "--analyze-elf", "--elf-owner", "final", *options]) == 0
    direct = json.loads(capsys.readouterr().out)
    assert direct == replayed and scans == [image]
    assert direct["profile"]["library_path"] == ["/custom"]
    assert direct["coverage"]["elf"]["complete"] == (case != "partial")
    requirement, = direct["requirements"]
    assert requirement["root"] == "/bin/app"
    if case == "missing":
        assert requirement["status"] == "missing"
        assert direct["coverage"]["unresolved"] == 1
    else:
        assert requirement["candidates"] == [{"path": "/custom/answer.so.1", "links": ["/custom/libanswer.so"]}]
    if case == "restricted":
        assert direct["coverage"]["unaudited"] == ["/custom/answer.so.1"]
    if case == "partial":
        assert direct["coverage"]["unaudited"] == ["/bad"]
        assert direct["coverage"]["elf"]["errors"][0]["path"] == "/bad"
    if case == "resolved":
        baseline = tmp_path / "baseline.json"
        baseline.write_text(json.dumps(replayed))
        assert sbom([*args, "--analyze-elf", *options, "--baseline", str(baseline), "--check"]) == 0
        assert json.loads(capsys.readouterr().out)["comparison"]["requirements"]["new_unresolved"] == []


def test_sbom_multi_image_direct_and_replay(tmp_path, capsys):
    from bst_tools.tree.sbom_cli import main as sbom

    build_archives(tmp_path)
    images = [tmp_path / "app.tar", tmp_path / "complete.tar"]
    with tarfile.open(images[1], "w") as tar:
        tar.add(tmp_path / "app", arcname="bin/app")
        tar.add(tmp_path / "libanswer.so", arcname="lib/libanswer.so")
    flags = ["--format", "json", "--needed", "libanswer.so"]
    reports = []
    for image in images:
        assert main(["--archive", "image.bst", str(image), "--json"]) == 0
        saved = image.with_suffix(".json")
        saved.write_text(capsys.readouterr().out)
        flags += ["--image", str(image)]
        reports += ["--elf", str(saved)]
    assert sbom([*flags, "--analyze-elf"]) == 0
    direct = json.loads(capsys.readouterr().out)
    assert sbom([*flags, *reports]) == 0
    assert direct == json.loads(capsys.readouterr().out)
    statuses = {row["name"]: row["matches"][0]["status"] for row in direct["images"]}
    assert statuses == {str(images[0]): "missing", str(images[1]): "resolved"}


def test_live_paths_once_per_nonempty_provider(monkeypatch):
    from unittest.mock import Mock

    from bst_tools.elf import cli

    graph = Mock(selected={"app", "empty"})
    graph.nodes = {name: {"kind": "manual", "state": "cached", "full-key": name} for name in graph.selected}
    graph.paths.return_value = [["app"]]
    project = Mock()
    project.graph.return_value = graph
    monkeypatch.setattr(cli, "Project", Mock(return_value=project))
    results = [cli.artifacts.ReadResult(name, Mock()) for name in ("app", "empty")]
    monkeypatch.setattr(cli.artifacts, "read_many", Mock(return_value=results))
    inspect = Mock(side_effect=[([{}, {}], []), ([], [])])
    monkeypatch.setattr(cli, "inspector", lambda: inspect)
    entries, coverage = cli.collect(cli.parser().parse_args(["app"]), Mock())
    assert coverage["complete"] and len(entries) == 2
    assert all(record["dependency_paths"] == [["app"]] for record in entries)
    graph.paths.assert_called_once_with("app")

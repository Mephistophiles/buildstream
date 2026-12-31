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
"""An archive association alone cannot satisfy a bound size budget."""

import hashlib
import json
from types import SimpleNamespace

import pytest

from bst_tools.tree import api, lint, size

from .test_contracts import check
from .test_lint_baseline import config
from .test_semantic import graph
from .test_size import archive

APP = "tools.bst:app.bst"
RULE = {"type": "size-growth", "id": "bytes", "max-increase": 0, "require-bound": True}


@pytest.fixture
def exported(tmp_path, stub_bst, monkeypatch, capsys):
    def capture(label, key, count):
        g = graph({("image.bst", APP): ["run"], (APP, "compiler.bst"): ["build"]}, targets=["image.bst"])
        g.metadata.update(project="demo", options={}, bst_version="2.8.2", plugins_sha256="c" * 64)
        g.nodes["image.bst"].update(kind="stack", key=None)
        g.nodes[APP]["key"] = key
        snapshot = tmp_path / (label + ".json")
        api.write_snapshot(g, snapshot)
        tar = archive(tmp_path / (label + ".tar"), [("app", b"x" * count)])

        class Runner:
            def __init__(self, *_):
                pass

            def runner(self, argv, *, stdout_file, **kwargs):
                stdout_file.write(tar.read_bytes())
                return SimpleNamespace(returncode=0, timed_out=False, truncated=False)

            def cancel(self):
                pass

        def identities(self, names, fields):
            assert names == [APP]
            return [{"full-key": key, "artifact-cas-digest": ""}]

        monkeypatch.setattr(size, "capture", lambda *a, **kw: g)
        monkeypatch.setattr(size, "CliRunner", Runner)
        monkeypatch.setattr(size.Project, "report", identities)
        dest = tmp_path / label
        assert size.main(["image.bst", "--json", "--export-dir", str(dest)]) == 0
        live = json.loads(capsys.readouterr().out)
        check("bst-du", live)
        assert live["total"]["file_bytes"] == count
        assert live["elements"][0]["measurement"] == {"source": "skipped"}
        assert live["elements"][1]["measurement"] == {"source": "checkout", "element": APP, "key": key}
        manifest = dest / "manifest.json"
        (record,) = json.loads(manifest.read_text())["artifacts"]
        assert record["sha256"] == hashlib.sha256(tar.read_bytes()).hexdigest()
        path = dest / "live.du"
        path.write_text(json.dumps(live))
        return SimpleNamespace(
            snapshot=str(snapshot),
            tar=str(dest / record["archive"]),
            live=str(path),
            manifest=manifest,
            args=["--snapshot", str(snapshot), "--json"],
            offline=str(dest / "offline.du"),
        )

    return capture


def compare(tmp_path, before, after, old, new, rules=None):
    return [
        "--strict-context",
        "--baseline",
        before.snapshot,
        "--snapshot",
        after.snapshot,
        "--config",
        str(config(tmp_path, rules or [RULE])),
        "--baseline-size",
        old,
        "--size",
        new,
    ]


def test_same_length_swapped_archive_and_valid_growth(tmp_path, exported, capsys, monkeypatch):
    before = exported("old", "a" * 64, 5)
    after = exported("new", "b" * 64, 20)
    monkeypatch.setattr(size, "resolve_bst", lambda: pytest.fail("offline import invoked BuildStream"))
    for case in (before, after):
        assert size.main(case.args + ["--export-manifest", str(case.manifest)]) == 0
        report = json.loads(capsys.readouterr().out)
        check("bst-du", report)
        assert report["coverage"]["may_fetch"] is False
        assert report["elements"][1]["measurement"]["source"] == "export"
        with open(case.offline, "w") as stream:
            json.dump(report, stream)

    assert lint.main(compare(tmp_path, before, before, before.live, before.offline)) == 0
    assert "binding required" in capsys.readouterr().out
    assert lint.main(compare(tmp_path, before, after, before.offline, after.live) + ["--json"]) == 1
    result = json.loads(capsys.readouterr().out)
    check("bst-lint", result)
    (metric,) = result["metrics"]
    assert (metric["before"], metric["after"], metric["delta"]) == (5, 20, 15)
    assert metric["size_evidence"] == {
        "required": True,
        "before": {"export": 1, "skipped": 1},
        "after": {"checkout": 1, "skipped": 1},
    }
    assert size.main(after.args + ["--export-manifest", str(before.manifest)]) == 2
    assert APP in capsys.readouterr().err
    with open(before.tar, "rb") as old, open(after.tar, "wb") as new:
        new.write(old.read())
    assert size.main(after.args + ["--export-manifest", str(after.manifest)]) == 2
    assert "digest mismatch" in capsys.readouterr().err

    # Plain archive mode remains available, even with strict graph context.
    assert size.main(after.args + ["--archive", APP, before.tar]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["elements"][1]["measurement"] == {"source": "archive"}
    loose = dict(RULE, id="loose", **{"require-bound": False})
    for source in ("unbound_archive", "legacy"):
        if source == "legacy":
            for row in data["elements"]:
                del row["measurement"]
        with open(after.offline, "w") as stream:
            json.dump(data, stream)
        assert lint.main(compare(tmp_path, before, after, before.live, after.offline, [loose])) == 0
        assert source in capsys.readouterr().out
        args = compare(tmp_path, before, after, before.live, after.offline, [loose, RULE])
        assert lint.main(args + ["--fail-on", "never"]) == 2
        assert "require-bound rejected after" in capsys.readouterr().err
        assert lint.main(compare(tmp_path, after, after, after.offline, after.live)) == 2
        assert "require-bound rejected before" in capsys.readouterr().err


@pytest.mark.parametrize("damage", ["key", "element", "sha256", "size", "archive", "duplicate", "absent", "truncated"])
def test_export_requires_complete_matching_records(exported, capsys, damage):
    case = exported("test", "a" * 64, 5)
    data = json.loads(case.manifest.read_text())
    records = data["artifacts"]
    if damage == "duplicate":
        records.append(records[0])
    elif damage == "absent":
        records.clear()
    elif damage == "truncated":
        with open(case.tar, "wb") as stream:
            stream.write(b"partial")
    else:
        records[0][damage] = {
            "key": "a",
            "element": "app.bst",
            "sha256": "0" * 64,
            "size": True,
            "archive": "../000000.tar",
        }[damage]
    case.manifest.write_text(json.dumps(data))
    assert size.main(case.args + ["--export-manifest", str(case.manifest)]) == 2
    assert not capsys.readouterr().out


def test_export_is_live_only_and_never_overwrites(tmp_path, exported, capsys):
    case = exported("test", "a" * 64, 5)
    original = case.manifest.read_bytes()
    assert size.main(["image.bst", "--export-dir", str(case.manifest.parent)]) == 2
    assert case.manifest.read_bytes() == original
    dest = tmp_path / "new"
    assert size.main(case.args + ["--archive", APP, case.tar, "--export-dir", str(dest)]) == 2
    assert not dest.exists()
    assert size.main(case.args + ["--export-manifest", str(case.manifest), "--cas"]) == 2
    assert size.main(case.args + ["--export-manifest", str(case.manifest), "--archive", APP, case.tar]) == 2
    assert lint.main(compare(tmp_path, case, case, case.live, case.live, [{**RULE, "require-bound": "false"}])) == 2
    assert "boolean" in capsys.readouterr().err


@pytest.mark.parametrize("damage", ["owner", "observed-key", "short", "claim", "fetch", "skipped", "unknown-source"])
def test_evidence_is_checked_before_budget(tmp_path, exported, capsys, damage):
    case = exported("test", "a" * 64, 5)
    with open(case.live) as stream:
        data = json.load(stream)
    skipped, app = data["elements"]
    if damage == "owner":
        app["measurement"]["element"] = "app.bst"
    elif damage == "observed-key":
        app["measurement"]["key"] = "b" * 64
    elif damage == "short":
        app["key"] = app["measurement"]["key"] = "a"
        g = api.read_snapshot(case.snapshot)
        g.nodes[APP]["key"] = "a"
        api.write_snapshot(g, case.snapshot)
    elif damage == "claim":
        app["measurement"] = {"source": "archive", "bound": True}
    elif damage == "fetch":
        data["coverage"]["may_fetch"] = False
    elif damage == "skipped":
        skipped["measurement"] = {"source": "archive"}
    else:
        app["measurement"]["source"] = "future"
    with open(case.offline, "w") as stream:
        json.dump(data, stream)
    args = compare(tmp_path, case, case, case.offline, case.offline)
    args.remove("--strict-context")
    assert lint.main(args + ["--fail-on", "never"]) == 2
    assert "bst-du" in capsys.readouterr().err


def test_changed_checkout_key_leaves_no_export(tmp_path, exported, monkeypatch, capsys):
    exported("test", "a" * 64, 5)
    monkeypatch.setattr(size.Project, "report", lambda *_: [{"full-key": "b" * 64, "artifact-cas-digest": ""}])
    dest = tmp_path / "stale"
    assert size.main(["image.bst", "--json", "--export-dir", str(dest)]) == 2
    report = json.loads(capsys.readouterr().out)
    assert report["elements"][1]["measurement"] == {"source": "missing"}
    assert report["coverage"]["missing"] == [APP]
    assert not dest.exists()

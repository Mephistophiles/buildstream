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
"""Exercise the installed index path against the independent direct reader."""

import json
import os
import sqlite3
import tarfile
from contextlib import closing

import pytest

from bst_tools.tree import release_scope, sbom_index
from bst_tools.tree.sbom import analyze
from bst_tools.tree.sbom_cli import main

from . import test_assembly, test_release_scope, test_sbom
from .test_containment import bundle, fixture, pack
from .test_contracts import check
from .test_release import identity, save
from .test_release_scope import declaration, flags, publish, reasons, results

releases = test_release_scope.releases
overlay = test_assembly.overlay
evidence = test_sbom.evidence


def run(capsys, args, db=None, *, status=0):
    command = [*args, "--json"]
    if db:
        command.extend(["--index", db, "--index-stats"])
    code = main([str(token) for token in command])
    streams = capsys.readouterr()
    assert code == status, streams.err
    if status:
        assert not streams.out
        return streams.err
    return json.loads(streams.out), json.loads(streams.err) if db else None


def compare(capsys, args, db):
    direct, _ = run(capsys, args)
    cold, _ = run(capsys, args, db)
    warm, _ = run(capsys, args, db)
    assert direct == cold == warm
    check("bst-sbom", warm)
    return warm


def snapshot(db):
    with closing(sqlite3.connect(db)) as conn:
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()
        return list(conn.iterdump())


def test_scope_order_limits_ties_and_rebuild(releases, tmp_path, capsys, monkeypatch):
    scope, bundles = releases
    db = tmp_path / "cache.db"
    for tar in tmp_path.glob("*.tar"):
        tar.unlink()
    args = ["--release-scope", scope, *flags(bundles)]
    base = ["--output", "base:img"]
    reference = compare(capsys, args + base, db)
    assert len(results(reference)["device:img"]) == 3
    assert reference["coverage"]["limits"]["entries"] == 100000
    with monkeypatch.context() as patch:
        patch.setattr(sbom_index, "_decode_report", lambda *a: pytest.fail("reparsed an unchanged report"))
        for options in (
            ["--from-release", "base", "--relation", "verified"],
            ["--source-revision", "platform/base", "a" * 40, "--relation", "build-use"],
            ["--element", "app.bst", "--upstream"],
            ["--destination", "/loose"],
            ["--destination", "/recovery/sdk.tar", "--output", "device:img"],
            [*base, "--max-depth", "1"],
            [*base, "--max-paths", "1"],
            [*base, "--max-entries", "3"],
        ):
            compare(capsys, args + options, db)
    db.unlink()
    rebuilt, stats = run(capsys, args + base, db)
    assert rebuilt == reference and stats["imported"] == 5 and stats["reused"] == 1
    assert not db.stat().st_mode & 0o077


def test_missing_changed_and_retired_evidence(releases, tmp_path, capsys):
    scope, bundles = releases
    db = tmp_path / "cache.db"
    args = ["--release-scope", scope, "--output", "base:img", "--relation", "contained"]
    full = args + flags(bundles)
    first, _ = run(capsys, full, db)
    partial = compare(capsys, args + flags([p for p in bundles if p[0] != "sdk"]), db)
    assert "device:img" not in results(partial) and "missing-repository" in reasons(partial)
    restored, stats = run(capsys, full, db)
    assert restored == first and stats["imported"] == 1
    (report,) = (tmp_path / "sdk").glob("?" * 64 + ".json")
    original = report.read_bytes()
    before = report.stat()
    report.write_bytes(original[:-1] + b" ")
    os.utime(report, ns=(before.st_atime_ns, before.st_mtime_ns))
    stale = compare(capsys, full, db)
    assert "stale-report" in reasons(stale) and "device:img" not in results(stale)
    report.unlink()
    assert "missing-report" in reasons(compare(capsys, full, db))
    report.write_bytes(original)
    assert run(capsys, full, db)[0] == first


def test_cycle_and_timeout(tmp_path, capsys):
    a, b = pack([("a", b"a")]), pack([("b", b"b")])
    publish(tmp_path, "a", "first", a, inputs=[declaration("second", "b", b)])
    publish(tmp_path, "b", "second", b, inputs=[declaration("first", "a", a)])
    bundles = [(name, tmp_path / name) for name in ("a", "b")]
    scope = save(tmp_path / "scope.json", release_scope.make_scope(bundles))
    args = ["--release-scope", scope, *flags(bundles), "--output", "a:img"]
    db = tmp_path / "x.db"
    assert "cycle" in reasons(compare(capsys, args, db))
    assert "time-limit" in reasons(compare(capsys, args + ["--timeout", "0.00000001"], db))


def test_overlay(overlay, tmp_path, capsys):
    scope, bundles, plan = overlay
    args = ["--release-scope", scope, *flags(bundles), "--assembly", plan, "--destination", "/config"]
    assert set(results(compare(capsys, args, tmp_path / "x.db"))) == {"overlay:img"}


def test_sparse_containment_and_explicit_scanning(tmp_path, capsys):
    a, b, _ = fixture()
    data = pack(
        [
            ("alias", (tarfile.SYMTYPE, "other")),
            ("duplicate", a),
            ("other", a),
            ("sdk.tar", b),
            ("unknown.zip", b"unsupported"),
            ("skip", b"ordinary"),
        ]
    )
    dest = bundle(tmp_path, {"root": data, "child": a})
    db = tmp_path / "x.db"
    args = ["--containment", dest, "--contents-of", "root"]
    plain = compare(capsys, args, db)
    assert [path["hops"][0]["evidence"]["index"] for path in plain["paths"]] == [1, 2]
    assert {item["reason"] for item in plain["coverage"]["stops"]} == {"opaque", "unsupported"}
    limited = compare(capsys, args + ["--max-entries", "2"], db)
    assert len(limited["paths"]) == 1 and not limited["coverage"]["complete"]
    expanded = compare(capsys, args + ["--scan-nested", "--artifact", "root", tmp_path / "root.tar"], db)
    assert expanded["coverage"]["expanded_bytes"] >= len(data)


def test_native_evidence_isolation(evidence, tmp_path, capsys):
    image, elf, opts, sha = evidence
    _, _, stripped = opts["transforms"][0]
    other = tmp_path / "alt"
    other.write_bytes(b"alternative")
    a = save(tmp_path / "a", analyze(image, elf=test_sbom.stream(elf), **opts))
    opts["transforms"].append(("strip", other, stripped))
    b = save(tmp_path / "b", analyze(image, **opts))
    c = save(tmp_path / "c", analyze(image))
    args = ["--report", "B", b, "--report", "A", a, "--report", "C", c]
    db = tmp_path / "x.db"
    result = compare(capsys, args + ["--provider", sha], db)
    rich, ambiguous, plain = result["images"]
    assert len(rich["matches"]) == 2 and ambiguous["possible"] and not plain["matches"]
    for query in (["--needed", "libmedia.so"], ["--file", "usr/bin/player"], ["--file", "/lib"]):
        compare(capsys, args + query, db)
    # Stable names and inventory, changed evidence. A stale coverage claim is rejected.
    report = json.loads(a.read_text())
    report["coverage"]["lto_gaps"] = -1
    save(a, report)
    run(capsys, args + ["--provider", sha], db, status=2)


def test_incremental_rollback_version_and_pruning(tmp_path, capsys, monkeypatch):
    db = tmp_path / "x.db"
    a, b = tmp_path / "a", tmp_path / "b"
    tar = tmp_path / "image.tar"

    def replace(path, data):
        tar.write_bytes(pack([("payload", data), ("extra", b"extra")]))
        save(path, analyze(tar))

    replace(a, b"first")
    replace(b, b"other")
    args = ["--report", "a", a, "--report", "b", b, "--provider", identity(b"first")["sha256"]]
    first, stats = run(capsys, args, db)
    assert stats == {"imported": 2, "reused": 0, "removed": 0, "postings": 1}
    assert first["images"][0]["matches"]
    previous = snapshot(db)
    replace(a, b"later")
    original = sbom_index._postings

    def interrupt(*args):
        yield next(original(*args))
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(sbom_index, "_postings", interrupt)
        run(capsys, args, db, status=130)
    assert snapshot(db) == previous
    run(capsys, args + ["--report", "a", b], db, status=2)
    assert snapshot(db) == previous
    current, stats = run(capsys, args, db)
    assert not current["images"][0]["matches"]
    assert current == run(capsys, args)[0]
    assert stats == {"imported": 1, "reused": 1, "removed": 1, "postings": 0}
    monkeypatch.setattr(sbom_index, "READER", 2)
    assert run(capsys, args, db)[1]["imported"] == 2
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT count(*) FROM reports WHERE reader=1").fetchone() == (0,)
        assert conn.execute("SELECT count(*) FROM postings").fetchone() == (4,)


def test_index_guards(tmp_path, capsys):
    root = bundle(tmp_path, {"img": fixture()[0]})
    args = ["--containment", root, "--contents-of", "img"]
    db = tmp_path / "unrelated.db"
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("CREATE TABLE notes(body TEXT)")
    old = db.read_bytes()
    run(capsys, args, db, status=2)
    assert db.read_bytes() == old
    link = tmp_path / "symlink"
    link.symlink_to(db)
    run(capsys, args, link, status=2)
    run(capsys, args, root / "x.db", status=2)
    assert not (root / "x.db").exists()
    run(capsys, [*args, "--index-stats"], status=2)
    run(capsys, ["--image", tmp_path / "img.tar"], db, status=2)


def test_reject_cas_and_mixed_indexes(tmp_path, capsys):
    root = bundle(tmp_path, {"img": fixture()[0]})
    args = ["--containment", root, "--contents-of", "img"]
    for mixed in (False, True):
        path = tmp_path / f"index-{mixed}.db"
        if mixed:
            run(capsys, args, path)
        with closing(sqlite3.connect(path, isolation_level=None)) as db:
            if not mixed:
                db.execute("PRAGMA application_id=0x42535443")
                db.execute("PRAGMA user_version=2")
            db.execute("CREATE TABLE trees(digest TEXT PRIMARY KEY)")
        before = path.read_bytes()
        assert "--index" in run(capsys, args, path, status=2)
        assert path.read_bytes() == before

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
"""Release-bound packaging, local observations and native link evidence."""

import copy
import json

import pytest

from bst_tools.tree import release_scope, release_search
from bst_tools.tree.link_map import digest
from bst_tools.tree.nested_tar import Limits
from bst_tools.tree.sbom import analyze
from bst_tools.tree.sbom_cli import main

from . import test_sbom
from .test_containment import pack
from .test_contracts import check
from .test_release import cli, identity, save
from .test_release_scope import declaration, flags, publish, reasons, results
from .test_trace import RECORDS

evidence = test_sbom.evidence


def publish_consumer(root, name, data, parent, *, report=None, **extra):
    tar = root / (parent + ".tar")
    dep = declaration(parent, parent, tar.read_bytes(), **extra)
    publish(
        root, name, name, data, inputs=[dep], files=[("dep", tar)], attachments=[("img", report)] if report else []
    )


def freeze(root, names, steps):
    bundles = [(name, root / name) for name in names]
    scope = save(root / "scope.json", release_scope.make_scope(bundles))
    path = save(root / "steps.json", {"format_version": 1, "scope_sha256": digest(scope), "steps": steps})
    return scope, bundles, path


def step(name, path, data, target=None, final=None, **extra):
    result = {
        "output": name + ":img",
        "operation": "copy" if target else "exclude",
        "sources": [{"input": name + ":dep", "path": path, **identity(data), **extra}],
    }
    if target:
        result["destination"] = {"path": target, **identity(data if final is None else final)}
    return result


def run(fixture, *args):
    scope, bundles, plan = fixture
    result = json.loads(cli("--release-scope", str(scope), *flags(bundles), "--assembly", str(plan), *args).stdout)
    check("bst-sbom", result)
    return result


@pytest.fixture
def overlay(tmp_path):
    base = pack([("first", b"one"), ("second", b"two"), ("third", b"three")])
    extra = pack([("config", b"override")])
    publish(tmp_path, "base", "base", base)
    publish(tmp_path, "overlay", "overlay", extra)
    image = pack([("renamed", b"one"), ("config", b"override"), ("loose", b"three")])
    a = declaration("base", "base", base)
    b = dict(declaration("overlay", "overlay", extra), id="other")
    publish(
        tmp_path,
        "sdk",
        "sdk",
        image,
        inputs=[a, b],
        files=[("dep", tmp_path / "base.tar"), ("other", tmp_path / "overlay.tar")],
    )
    steps = [
        step("sdk", "/first", b"one", "/renamed"),
        step("sdk", "/second", b"two", "/config"),
        step("sdk", "/third", b"three"),
        step("sdk", "/config", b"override", "/config"),
    ]
    steps[-1]["sources"][0]["input"] = "sdk:other"
    return freeze(tmp_path, ["base", "overlay", "sdk"], steps)


def test_only_survivors_and_explicit_paths(overlay):
    report = run(overlay, "--output", "base:img")
    assert report["coverage"]["complete"]
    assert results(report)["sdk:img"][0][0]["record"] == 0
    history = report["assembly"]["history"]
    assert [r["status"] for r in history] == ["delivered", "replaced", "excluded", "delivered"]
    assert history[1]["replaced_by"] == 3
    assert report["assembly"]["survival"][0] == {
        "source": "base:img",
        "consumer": "sdk:img",
        "total": 3,
        "delivered": 1,
        "status": "partial",
    }
    for path in ("/second", "/third"):
        assert run(overlay, "--output", "base:img", "--source-path", path)["result"] == "no-match-in-scope"
    assert set(results(run(overlay, "--destination", "/config"))) == {"overlay:img"}
    assert run(overlay, "--destination", "/loose")["result"] == "unknown"
    assert set(results(run(overlay, "--destination", "/renamed"))) == {"base:img"}
    scope, bundles, plan = overlay
    limited = release_search.query(scope, bundles, output="base:img", assembly=plan, limits=Limits(entries=8))
    assert limited["result"] == "unknown" and "entry-limit" in reasons(limited)


def test_invalid_last_write_masks_previous(overlay):
    path = overlay[-1]
    plan = json.loads(path.read_text())
    plan["steps"][-1]["sources"][0].update(identity(b"wrong"))
    save(path, plan)
    result = run(overlay, "--destination", "/config")
    assert result["result"] == "unknown" and "source-mismatch" in reasons(result)
    assert result["assembly"]["history"][1]["status"] == "replaced"


@pytest.mark.parametrize("error", ["scope", "path", "version", "consumer", "extra"])
def test_manifest_validation(overlay, error, capsys):
    scope, bundles, path = overlay
    plan = json.loads(path.read_text())
    row = plan["steps"][0]
    if error == "scope":
        plan["scope_sha256"] = "0" * 64
    if error == "path":
        row["destination"]["path"] = "/a/../b"
    if error == "version":
        plan["format_version"] = True
    if error == "consumer":
        row["sources"][0]["input"] = "base:dep"
    if error == "extra":
        row["private"] = "secret"
    save(path, plan)
    assert main(["--release-scope", str(scope), *flags(bundles), "--assembly", str(path), "--output", "base:img"]) == 2
    assert not capsys.readouterr().out


def products(root, evidence, analysis):
    image, _, opts, _ = evidence
    archive = opts["archives"][0][1].read_bytes()
    shared = opts["transforms"][-1][-1].read_bytes()
    publish(root, "codec", "codec", pack([("opt/libcodec.a", archive)]))
    publish_consumer(root, "media", image.read_bytes(), "codec", report=analysis)
    source = "/usr/lib/libmedia.so"
    link = step("media", "/opt/libcodec.a", archive, source, shared, archive="/opt/libcodec.a")
    link.update(operation="link", linked_sha256=digest(opts["links"][0][0]))
    steps = [link]
    for name in ("a", "b", "unrelated"):
        # Same payload alone cannot connect two paths.
        path, data = ("/usr/lib/plugin.so", b"\x7fELFplugin") if name == "unrelated" else (source, shared)
        publish_consumer(root, name, pack([("lib/media.so", data), ("lib/missing.so", shared)]), "media")
        steps.append(step(name, path, data, "/lib/media.so"))
    fixture = freeze(root, ["codec", "media", "a", "b", "unrelated"], steps)
    return fixture, ["--attach-report", "media:img", str(analysis)]


def test_member_strip_into_two_products_and_reverse(tmp_path, evidence, capsys):
    image, elf, opts, _ = evidence
    report = analyze(image, elf=test_sbom.stream(elf), **opts)
    fixture, flags_ = products(tmp_path, evidence, save(tmp_path / "media-report.json", report))
    result = run(fixture, *flags_, "--output", "codec:img", "--member", "decode.o")
    assert set(results(result)) == {"media:img", "a:img", "b:img"}
    assert len(results(result)["b:img"][0]) == 2
    link = result["assembly"]["history"][0]
    assert link["members"][0]["member"] == "decode.o"
    assert [r["kind"] for r in link["transforms"]] == ["strip"]
    assert [(r["root"], r["needed"]) for r in link["requirements"]] == [("/usr/bin/player", "libmedia.so")]
    back = run(fixture, *flags_, "--output", "a:img", "--destination", "/lib/media.so")
    assert [hop["record"] for hop in results(back)["codec:img"][0]] == [1, 0]
    assert not results(run(fixture, *flags_, "--output", "codec:img", "--member", "discarded.o"))
    assert run(fixture, "--output", "codec:img")["result"] == "unknown"
    scope, bundles, plan = fixture
    args = ["--release-scope", str(scope), *flags(bundles), "--assembly", str(plan), *flags_, "--output", "codec:img"]
    assert main(args) == 0
    text = capsys.readouterr().out
    assert "decode.o" in text and "strip" in text and "player" in text
    assert main([*args, "--member", "discarded.o"]) == 0
    text = capsys.readouterr().out
    assert "discarded.o" in text and "no-match-in-scope" in text and "source files" not in text
    (tmp_path / "media-report.json").write_text(json.dumps(report) + " ")
    assert main(args) == 2 and not capsys.readouterr().out


@pytest.mark.parametrize("error", ["ambiguous-member", "ambiguous-transform", "missing-transform"])
def test_uncertain_link_never_delivered(tmp_path, evidence, error):
    image, _, opts, _ = evidence
    if error == "ambiguous-member":
        archive = opts["archives"][0][1]
        archive.write_bytes(archive.read_bytes() + test_sbom.ar_member("decode.o/"))
    if error == "ambiguous-transform":
        opts["transforms"].append(("objcopy", image, opts["transforms"][0][-1]))
    config = dict(opts, transforms=[]) if error == "missing-transform" else opts
    analysis = save(tmp_path / "attachment.json", analyze(image, **config))
    fixture, args = products(tmp_path, evidence, analysis)
    result = run(fixture, *args, "--output", "codec:img")
    assert result["result"] == "unknown" and error in reasons(result)


def test_emitted_lto_symbol_and_script_refs(tmp_path, evidence):
    image, _, opts, _ = evidence
    linked, link_map = opts["links"][0]
    link_map.write_text("""   VMA    LMA   Size Align Out In Symbol
  100 100 10 1         media.so.lto.o:(.text)
  101 101  4 1                 decode
""")
    module = "/opt/libcodec.a(decode.o at 8)"
    resolution = tmp_path / "resolution"
    resolution.write_text(f"{module}\n-r={module},decode,plx\n")
    script = tmp_path / "codec.ld"
    script.write_text("GROUP (/opt/libcodec.a)")
    opts["transforms"][0] = ("objcopy", linked, opts["transforms"][0][-1])
    report = analyze(image, **opts, lto=[(linked, resolution)], scripts=[(linked, script)])
    fixture, args = products(tmp_path, evidence, save(tmp_path / "analysis.json", report))
    result = run(fixture, *args, "--output", "codec:img")
    row = result["assembly"]["history"][0]
    assert row["status"] == "delivered" and row["transforms"][0]["kind"] == "objcopy"
    member = row["members"][0]
    assert member["lto_symbols"] == ["decode"] and member["lto"] == [0] and member["scripts"] == [[0, 0]]


def test_observation_binds_published_attempt_and_control(tmp_path):
    path = RECORDS[5]["path"]
    publish(tmp_path, "src", "src", pack([(path[1:], b"header")]))
    staged = {"output": "img", "path": path, **{k: RECORDS[2][k] for k in ("provider", "artifact")}}
    publish_consumer(tmp_path, "app", pack([("output", b"header")]), "src", staged=staged)
    fixture = freeze(tmp_path, ["src", "app"], [step("app", path, b"header", "/output", action=1)])
    args = ["--output", "src:img"]
    assert "missing-journal" in reasons(run(fixture, *args))
    journal = tmp_path / "trace.jsonl"
    args.extend(["--input-trace", "app:dep", str(journal)])

    def observe(rows, *extra):
        journal.write_text("".join(json.dumps(r) + "\n" for r in rows))
        return run(fixture, *args, *extra)

    rows = copy.deepcopy(RECORDS)
    rows[0]["observer"] = "file-access"
    rows[5]["operation"] = "read"
    rows[6]["digest"] = digest_bytes = identity(b"files tree")["sha256"] + "/10"
    control = tmp_path / "plain.tar"
    control.write_bytes(pack([("output", b"header")], mtime=33))
    valid = observe(rows, "--control-artifact", "app:img", str(control))
    assert valid["coverage"]["complete"]
    assert results(valid)["app:img"][0][0]["record"] == 0
    case = valid["assembly"]["controls"]["app:img"]
    assert case["same_inventory"] and not case["same_transport"]
    assert valid["assembly"]["history"][0]["trace"]["tree"] == digest_bytes
    control.write_bytes(pack([("output", b"different")]))
    assert "control-inventory-mismatch" in reasons(observe(rows, "--control-artifact", "app:img", str(control)))
    header, attempt, stage, _request, action, read, finish, stats, end = rows
    retry = [dict(r, attempt=2) for r in rows[1:7]]
    for reason, events in (
        ("wrong-run", [dict(header, run_id="elsewhere"), *rows[1:]]),
        ("wrong-attempt", [header, *retry, stats, end]),
        ("attempt-cached", [header, dict(attempt, status="cached"), stats, end]),
        ("attempt-pulled", [header, dict(attempt, status="pulled"), stats, end]),
        ("attempt-failed", [*rows[:6], dict(finish, status="failed"), *retry, stats, end]),
        ("ambiguous-owner", [*rows[:3], dict(stage, provider="other.bst"), *rows[3:]]),
        ("output-tree-missing", [*rows[:6], dict(finish, digest=None), stats, end]),
        ("output-tree-mismatch", [*rows[:6], dict(finish, digest="stale"), stats, end]),
        ("action-remote", [*rows[:4], dict(action, mode="remote"), finish, stats, end]),
        ("event-loss", [*rows[:7], dict(stats, dropped=1), end]),
        ("no-read", [*rows[:5], dict(read, operation="openat"), finish, stats, end]),
        ("no-read", [*rows[:5], dict(read, operation="execve"), finish, stats, end]),
    ):
        result = observe(events)
        assert result["result"] == "unknown" and reason in reasons(result), reason


def test_cross_release_transform_and_digest_checks(tmp_path):
    before = tmp_path / "original"
    before.write_bytes(b"original")
    after = tmp_path / "stripped"
    after.write_bytes(b"stripped")
    image = tmp_path / "input.tar"
    image.write_bytes(pack([("lib", after.read_bytes())]))
    report = analyze(image, transforms=[("strip", before, after)])
    publish(tmp_path, "raw", "raw", pack([("lib", before.read_bytes())]))
    attachment = save(tmp_path / "report.json", report)
    publish_consumer(tmp_path, "app", image.read_bytes(), "raw", report=attachment)
    row = step("app", "/lib", before.read_bytes(), "/lib", after.read_bytes())
    row["operation"] = "transform"
    fixture = freeze(tmp_path, ["raw", "app"], [row])
    args = ["--attach-report", "app:img", str(attachment), "--output", "raw:img"]
    assert run(fixture, *args)["result"] == "found"
    plan = json.loads(fixture[-1].read_text())
    plan["steps"][0]["operation"] = "copy"
    save(fixture[-1], plan)
    assert "copy-mismatch" in reasons(run(fixture, *args))
    plan["steps"][0]["destination"].update(identity(b"original"))
    save(fixture[-1], plan)
    assert "destination-mismatch" in reasons(run(fixture, *args))

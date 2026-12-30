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
"""One private journal per operation, with independent checks for every binding."""

import copy
import json
from unittest.mock import patch

import pytest

from bst_tools.core.json_input import Budget
from bst_tools.tree import api, release, release_journal, release_search, trace

from .test_assembly import freeze, step
from .test_containment import pack
from .test_release import identity
from .test_release_scope import declaration, publish, witness
from .test_trace import RECORDS

PATH = RECORDS[5]["path"]
STAGED = {"output": "img", "path": PATH, **{k: RECORDS[2][k] for k in ("artifact", "provider")}}
TREE = identity(b"files tree")["sha256"] + "/10"


def write(path, rows):
    path.write_bytes(b"".join(map(trace.encode, rows)))
    return path


def events():
    rows = copy.deepcopy(RECORDS)
    rows[0]["observer"] = "file-access"
    rows[3]["executable"] = "private-tool-never-publish"
    rows[5]["operation"] = "read"
    rows[6]["digest"] = TREE
    return rows


def project(root, journals, *, bind=True):
    data = pack([(PATH[1:], b"header")])
    publish(root, "src", "src", data)
    inputs, files, traces, steps, outputs = [], [], [], [], []
    for i, journal in enumerate(journals):
        name = f"dep{i}"
        inputs.append(dict(declaration("src", "src", data, staged=STAGED), id=name, line=i + 1))
        files.append((name, root / "src.tar"))
        traces.append((name, journal))
        outputs.append((name, b"header"))
        record = step("app", PATH, b"header", "/" + name, action=1)
        record["sources"][0]["input"] = "app:" + name
        steps.append(record)
    publish(root, "app", "app", pack(outputs), inputs=inputs, files=files, traces=traces if bind else ())
    scope, bundles, plan = freeze(root, ["src", "app"], steps)
    return api.ReleaseInputs(scope, bundles, assembly=plan, traces=[("app:" + k, p) for k, p in traces])


def search(side):
    return release_search.query(side.scope, side.bundles, assembly=side.assembly, traces=side.traces, output="src:img")


@pytest.mark.parametrize("count", [1, 8, 32])
def test_one_replay_per_operation(tmp_path, count):
    journal = write(tmp_path / "trace", events())
    alias = tmp_path / "alias"
    alias.hardlink_to(journal)
    paths = [journal if i % 2 == 0 else alias for i in range(count)]
    traces = [(f"dep{i}", path) for i, path in enumerate(paths)]
    with patch.object(trace, "replay", wraps=trace.replay) as calls:
        side = project(tmp_path, paths)
        assert calls.call_count == 1
        manifest, _ = release.validate_release(tmp_path / "app", traces=traces)
        assert calls.call_count == 2
        result = search(side)
        assert calls.call_count == 3
    expected = {"journal": identity(journal.read_bytes()), "action": 1, "operation": "read"}
    assert [row["use"] for row in manifest["inputs"]] == [expected] * count
    history = result["assembly"]["history"]
    assert result["coverage"]["complete"] and len(history) == count
    assert all(row["trace"] == dict(expected, tree=TREE) for row in history)

    # Independent files with the same bytes must give the same per-binding output.
    separate = []
    for key, path in side.traces:
        clone = tmp_path / key.split(":")[1]
        clone.write_bytes(path.read_bytes())
        separate.append((key, clone))
    independent = api.ReleaseInputs(side.scope, side.bundles, assembly=side.assembly, traces=separate)
    assert search(independent) == result
    assert (
        release.validate_release(tmp_path / "app", traces=[(k.split(":")[1], p) for k, p in separate])[0] == manifest
    )


def test_separate_journals_with_same_run_and_stale_bytes(tmp_path):
    a = write(tmp_path / "a", events())
    rows = events()
    rows[5]["operation"] = "pread64"
    b = write(tmp_path / "b", rows)
    side = project(tmp_path, [a, b])
    traces = [("dep0", a), ("dep1", b)]
    result = search(side)
    assert [r["trace"]["operation"] for r in result["assembly"]["history"]] == ["read", "pread64"]
    rows[3]["executable"] = "changed"
    write(b, rows)
    with pytest.raises(ValueError, match="stale input trace"):
        release.validate_release(tmp_path / "app", traces=traces)
    assert [r["status"] for r in search(side)["assembly"]["history"]] == ["delivered", "stale-journal"]


def test_publication_order_and_assembly_action(tmp_path):
    rows = events()
    rows[6:6] = [dict(rows[4], action=2), dict(rows[5], action=2, operation="execve")]
    path = write(tmp_path / "journal", rows)
    side = project(tmp_path, [path] * 3)
    manifest, _ = release.validate_release(tmp_path / "app", traces=[("dep1", path)])
    assert all((r["use"]["operation"], r["use"]["action"]) == ("execve", 2) for r in manifest["inputs"])
    plan = json.loads(side.assembly.read_text())
    for i, entry in enumerate(plan["steps"], 1):
        entry["sources"][0]["action"] = i
    side.assembly.write_text(json.dumps(plan))
    history = search(side)["assembly"]["history"]
    assert [row["status"] for row in history] == ["delivered", "no-read", "unknown-action"]
    assert history[0]["trace"]["operation"] == "read"


def test_binding_checks_do_not_share_a_verdict(tmp_path):
    rows = events()
    path = write(tmp_path / "trace", rows)
    side = project(tmp_path, [path] * 2, bind=False)
    spec = json.loads((tmp_path / "app.json").read_text())
    for field in ("path", "provider", "artifact"):
        bad = copy.deepcopy(spec["inputs"])
        bad[1]["staged"][field] += ".other"
        files = [(r["id"], tmp_path / "src.tar") for r in bad]
        with pytest.raises(ValueError, match="No positive trace witness"):
            publish(
                tmp_path,
                field,
                "app",
                (tmp_path / "app.tar").read_bytes(),
                inputs=bad,
                files=files,
                traces=[(k, path) for k, _ in files],
            )
        assert not (tmp_path / field).exists()

    def statuses(records):
        write(path, records)
        return [r["status"] for r in search(side)["assembly"]["history"]]

    overlap = dict(rows[2], provider="other.bst")
    assert statuses([*rows[:6], overlap, *rows[5:]]) == ["delivered"] * 2
    assert statuses([*rows[:5], dict(rows[5], operation="statx"), overlap, *rows[5:]]) == ["ambiguous-owner"] * 2
    assert statuses([*rows[:2], overlap, *rows[3:]]) == ["wrong-owner"] * 2
    assert statuses([*rows[:6], dict(rows[6], digest="wrong"), *rows[7:]]) == ["output-tree-mismatch"] * 2
    assert statuses([*rows[:6], dict(rows[6], digest=None), *rows[7:]]) == ["output-tree-missing"] * 2
    with pytest.raises(ValueError, match="footer"):
        statuses([*rows, rows[-1]])


def test_separate_budgets_for_private_bytes_bindings_and_lookups(tmp_path, monkeypatch):
    journal = witness(tmp_path)
    size = journal.stat().st_size
    rows = [{"id": k, "staged": STAGED, "status": "matched"} for k in ("a", "b")]
    pairs = [(r["id"], journal) for r in rows]
    budget = Budget(size)
    journals = release.read_journals(pairs, rows, budget)
    assert budget.remaining == 0
    assert journals["a"] is journals["b"]
    limits = journals["a"].limits
    assert (limits.unique_bytes, limits.bindings, limits.work) == (size, 2, 3)
    with pytest.raises(ValueError, match="byte limit"):
        release.read_journals(pairs, rows, Budget(size - 1))
    with monkeypatch.context() as patcher:
        patcher.setattr(release_journal, "MAX_BINDINGS", 1)
        with pytest.raises(ValueError, match="binding limit"):
            release.read_journals(pairs, rows, Budget(size))
    with monkeypatch.context() as patcher:
        patcher.setattr(release_journal, "MAX_WORK", 2)
        with pytest.raises(ValueError, match="lookup limit"):
            release.read_journals(pairs, rows, Budget(size))
    monkeypatch.setattr(release_journal, "MAX_WORK", 5)
    with pytest.raises(ValueError, match="lookup limit"):
        project(tmp_path, [journal, journal])
    assert not (tmp_path / "app").exists()


def test_index_never_caches_private_evidence_or_shares_side_limits(tmp_path, monkeypatch):
    path = write(tmp_path / "trace", events())
    side = project(tmp_path, [path] * 2)
    db = tmp_path / "index.db"
    monkeypatch.setattr(release_journal, "MAX_BINDINGS", 2)
    monkeypatch.setattr(release_journal, "MAX_WORK", 9)  # 3 index operations and 2 x 3 probes per side
    with patch.object(trace, "replay", wraps=trace.replay) as calls:
        direct = api.compare_releases(side, side, output="src:img")
        assert direct["coverage"]["complete"]
        for _ in range(2):
            assert api.compare_releases(side, side, output="src:img", index=db) == direct
        assert calls.call_count == 6
    for file in [db, *(tmp_path / "app").iterdir()]:
        assert b"private-tool-never-publish" not in file.read_bytes()
    altered = events()
    altered[3]["executable"] = "changed"
    write(path, altered)
    stale = api.compare_releases(side, side, output="src:img", index=db, require_complete=True)
    assert not stale["coverage"]["complete"] and stale["policy"]["status"] == 2
    write(path, events())
    monkeypatch.setattr(release_journal, "MAX_WORK", 8)
    with pytest.raises(ValueError, match="lookup limit"):
        search(side)


def test_journal_replaced_during_replay(tmp_path, monkeypatch):
    path = write(tmp_path / "trace", events())
    rows = [{"id": "dep", "status": "matched", "staged": STAGED}]
    original = trace.replay

    def replace(*args, **kwargs):
        result = original(*args, **kwargs)
        write(tmp_path / "replacement", events()).replace(path)
        return result

    monkeypatch.setattr(trace, "replay", replace)
    with pytest.raises(ValueError, match="journal changed"):
        release.read_journals([("dep", path)], rows, Budget())


def test_independent_attempts_in_one_journal(tmp_path):
    header, start, stage, request, action, read, finish, stats, end = events()
    second = [dict(row, attempt=2) for row in (start, stage, action, read, finish)]
    second[0].update(key="b" * 64, element="second.bst")
    second[3]["operation"] = "pread64"
    path = write(tmp_path / "trace", [header, start, stage, request, *second, action, read, finish, stats, end])
    rows = [{"id": k, "staged": STAGED, "status": "matched"} for k in ("a", "b")]
    pairs = [(r["id"], path) for r in rows]
    output = {"id": "app:img", "run": header["run_id"], "attempt": 2, "key": "b" * 64, "element": "second.bst"}
    journal = release.read_journals(pairs, rows, Budget())["b"]
    assert journal.publication(output, rows[1])["operation"] == "pread64"
    source = {"action": 1, "path": PATH}
    journal = release.read_journals(pairs, rows, Budget(), assembly=True)["b"]
    record = {}
    assert journal.check(output, rows[1], source, record) is None
    assert record["trace"]["operation"] == "pread64"
    for change in ({"attempt": 1}, {"key": start["key"]}, {"element": start["element"]}):
        assert journal.check({**output, **change}, rows[1], source, {}) == "wrong-attempt"

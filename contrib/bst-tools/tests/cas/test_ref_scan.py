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
"""Changes to live metadata must not turn into apparent cache removals."""

import os
from threading import Event

import pytest

from bst_tools.cas import ref_scan
from bst_tools.cas.cache import MAX_ERRORS, index_cache
from bst_tools.cas.index import Index
from bst_tools.cas.reapi import Source
from bst_tools.core.cancellation import Cancelled

from .test_cache import write_ref


def test_identity_checked_before_and_after_read(tmp_path, monkeypatch):
    current = write_ref(tmp_path, "key")
    replacement = write_ref(tmp_path, "new")
    parent = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        listed = current.stat()
        replacement.replace(current)
        with pytest.raises(ValueError, match="before opening"):
            ref_scan.read_metadata(parent, current.name, listed)

        # Mutate the opened inode between the two fstat calls, retaining its size.
        fstat = os.fstat
        before = current.stat()

        def change(fd):
            info = fstat(fd)
            if os.path.samestat(info, before):
                os.utime(current, ns=(before.st_atime_ns, before.st_mtime_ns - 1_000_000_000))
            return info

        monkeypatch.setattr(os, "fstat", change)
        with pytest.raises(ValueError, match="during read"):
            ref_scan.read_metadata(parent, current.name, before)
    finally:
        os.close(parent)


def test_directory_links_and_special_files_are_never_read(cas, database, tmp_path):
    refs = tmp_path / "refs"
    path = write_ref(refs, "p/ok/key", cas.tree())
    (refs / "alias").symlink_to(path.parent, target_is_directory=True)
    (refs / "link").symlink_to(path)
    os.mkfifo(refs / "pipe")
    with Index(cas.directory, database) as index:
        report = index_cache(index, refs)
        assert not report["complete"] and report["indexed_trees"] == 1
        assert {row["ref"] for row in report["errors"]} == {"alias", "link", "pipe"}
        with pytest.raises(OSError):
            index_cache(index, refs / "alias")


def test_source_and_artifact_scans_are_independent(cas, database, tmp_path):
    refs = tmp_path / "refs"
    sources = tmp_path / "elementsources"
    sources.mkdir()
    source = Source()
    source.files.hash, size = cas.tree().split("/")
    source.files.size_bytes = int(size)
    data = source.SerializeToString()
    (sources / "key").write_bytes(data)

    with Index(cas.directory, database) as index:
        result = index_cache(index, sources, sources=True, progress=lambda _: write_ref(refs, "p/e/key"))
        assert result["complete"] and result["indexed_trees"] == 1
        result = index_cache(index, refs, progress=lambda _: (sources / "other").write_bytes(data))
        assert result["complete"] and result["without_files"] == 1
        result = index_cache(index, sources, sources=True, progress=lambda _: (sources / "new").write_bytes(data))
        assert not result["complete"] and any(row["ref"] == "new" for row in result["errors"])
        assert index_cache(index, sources, sources=True)["complete"]


def test_omitted_errors_and_scan_limits(cas, database, tmp_path, monkeypatch):
    refs = tmp_path / "refs"
    write_ref(refs, "a", cas.tree())
    for i in range(MAX_ERRORS + 5):
        write_ref(refs, f"bad-{i}", version=99)
    with Index(cas.directory, database) as index:
        result = index_cache(index, refs)
        assert not result["complete"] and result["indexed_trees"] == 1
        assert len(result["errors"]) == MAX_ERRORS + 1
        assert result["errors"][-1]["message"] == "5 additional diagnostics omitted"
        for limit in ("MAX_ENTRIES", "MAX_NAME_BYTES", "MAX_DEPTH"):
            with monkeypatch.context() as patch:
                refs = tmp_path / limit
                write_ref(refs, "p/e/key")
                patch.setattr(ref_scan, limit, 1)
                result = index_cache(index, refs)
                assert not result["complete"]
                assert any("limit exceeded" in row["message"] for row in result["errors"])


@pytest.mark.parametrize("phase", ["read", "reconcile"])
def test_cancelled_scan_propagates_and_can_retry(cas, database, tmp_path, monkeypatch, phase):
    refs = tmp_path / "refs"
    path = write_ref(refs, "p/e/key", cas.tree())
    initial = path.stat()
    cancel = Event()
    with Index(cas.directory, database, cancelled=cancel) as index:
        with monkeypatch.context() as patch:
            if phase == "reconcile":
                original = ref_scan._reconcile

                def stop(*args):
                    cancel.set()
                    return original(*args)

                patch.setattr(ref_scan, "_reconcile", stop)

            def receive(*_):
                if phase == "read":
                    cancel.set()
                    index.check()

            with pytest.raises(Cancelled):
                index_cache(index, refs, on_metadata=receive)
        cancel.clear()
        assert index_cache(index, refs)["complete"]
    assert path.stat().st_ctime_ns == initial.st_ctime_ns


def test_symlink_loop_at_root_is_a_cli_error(cas, database, tmp_path, capsys):
    import json

    from bst_tools.cas.cli import main

    refs = tmp_path / "refs"
    refs.symlink_to(refs)
    args = ["--cas-directory", str(cas.directory), "--cas-index", str(database), "--refs-directory", str(refs)]
    for command in ("explore", "index-cache"):
        assert main([command, *args, "--json"]) == 2
        report = json.loads(capsys.readouterr().out)
        assert not report["complete"] and report["error"]

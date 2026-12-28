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
"""Artifact manifests and on-demand analyses; archive links are never extracted."""

from contextlib import contextmanager
from dataclasses import asdict
import os
from pathlib import Path
import shutil
import tarfile
import tempfile
import threading

from bst_tools import artifacts
from bst_tools.core.project import Project
from bst_tools.core.archive import (
    archive_name, archive_text_diff, check_cancelled, compare_entries, FILE_KINDS,
)
from bst_tools.core.process import Cancelled, CommandRunner

ERROR_STATUSES = ("error", "unavailable", "timeout")
ABI_NOTE = (
    "No reported ABI change is not a completeness guarantee. Type comparisons depend on debug information; "
    "without it abidiff can only compare available ELF interfaces. Exit 4 requires review and does not prove compatibility."
)


class ArtifactComparison:
    def __init__(
        self,
        old,
        new,
        *,
        archives=False,
        cas_options=None,
        cas_trees=False,
        directory=None,
        options=(),
        paths=(),
        show_all=False,
        timeout=120,
        report_limit=1024 * 1024,
        debug_old=(),
        debug_new=(),
        suppressions=(),
        bloaty_sources="sections,symbols",
        runner=None,
    ):
        if archives and (cas_options is not None or cas_trees):
            raise ValueError("Choose either archives or CAS")
        if cas_trees and cas_options is None:
            cas_options = {}
        self.inputs = old, new
        self.archives_mode = archives
        self.cas_options = cas_options
        self.cas_trees = cas_trees
        self.cas = None
        self.project = None if archives or cas_trees else Project(directory, options, run=self._show)
        self.paths, self.show_all = tuple(archive_name(path) for path in paths), show_all
        self.timeout, self.report_limit = timeout, report_limit
        self.debug = tuple(debug_old), tuple(debug_new)
        self.suppressions = tuple(suppressions)
        self.bloaty_sources = bloaty_sources
        self.cancelled = threading.Event()
        self.runner = runner or CommandRunner(self.cancelled)
        self.serial = threading.Lock()
        self.temporary = tempfile.TemporaryDirectory(prefix="bst-diff-")
        self.root = Path(self.temporary.name)
        self.archives = []
        self.records = []
        self.analyses = {}
        self.loaded = False

    @contextmanager
    def operation(self):
        with self.serial:
            check_cancelled(self.cancelled)
            try:
                yield
            finally:
                if self.cancelled.is_set():
                    self._cleanup()

    def close(self):
        self.cancelled.set()
        self.runner.cancel()
        if self.serial.acquire(blocking=False):
            try:
                self._cleanup()
            finally:
                self.serial.release()

    def _cleanup(self):
        try:
            if self.cas is not None:
                self.cas.close()
                self.cas = None
        finally:
            self.temporary.cleanup()

    def _show(self, args):
        result = self.runner(args, timeout=self.timeout, limit=self.report_limit)
        if result.timed_out or result.truncated or result.returncode:
            raise ValueError(result.stderr.strip() or "Cannot resolve artifact identities within time/output limits")
        return result.stdout

    def _load_cas(self):
        self.cas = artifacts.open_cas(**self.cas_options, cancelled=self.cancelled, serialized_workers=True)
        keys = dict.fromkeys(self.inputs)
        if self.cas_trees:
            loaded = {digest: artifacts.Artifact.from_tree(self.cas, digest) for digest in keys}
        else:
            loaded = {r.name: r.require() for r in artifacts.read_many(keys, project=self.project, index=self.cas)}
        return [loaded[value] for value in self.inputs]

    def _entries(self, artifact):
        if artifact.index is None:
            return artifact.entries
        # A directory digest changes for any descendant. Compare its own metadata only.
        result = {}
        for name in self.paths or artifact.entries:
            if name not in artifact.entries:
                continue
            entry = artifact.entries[name].copy()
            entry.pop("digest", None)
            if entry["type"] == "file":
                with artifact.stream(name) as stream:
                    entry["elf"] = stream.read(4) == b"\x7fELF"
            result[name] = entry
        return result

    def load(self, progress=lambda text: None):
        with self.operation():
            if self.loaded:
                return
            if self.cas_options is not None:
                progress("Reading local CAS files…")
                try:
                    self.archives = self._load_cas()
                except BaseException:
                    if self.cas is not None:
                        self.cas.close()
                        self.cas = None
                    raise
            else:
                for side, value in zip(("before", "after"), self.inputs):
                    if self.archives_mode:
                        progress(f"Hashing {side} artifact files…")
                        artifact = artifacts.Artifact.from_archive(value, cancelled=self.cancelled)
                    else:
                        progress(f"Exporting {side} artifact (may fetch)…")
                        artifact = artifacts.checkout(
                            self.project, value, self.root / (side + ".tar"), self.runner,
                            timeout=self.timeout, limit=self.report_limit, check_identity=False, cancelled=self.cancelled,
                        )
                    self.archives.append(artifact)
            self.inventories = [self._entries(a) for a in self.archives]
            self.records = compare_entries(
                *self.inventories, paths=self.paths, show_all=self.show_all or bool(self.paths)
            )
            self.loaded = True

    def pair(self, path, *, elf=False):
        if not self.loaded:
            return False
        entries = [entries.get(path, {}) for entries in self.inventories]
        return all(e.get("type") in FILE_KINDS and (not elf or e.get("elf")) for e in entries)

    def text_diff(self, path):
        with self.operation():
            return archive_text_diff(self.archives, path)

    def report(self):
        summary = {
            c: sum(r["change"] == c for r in self.records) for c in ("added", "removed", "modified", "unchanged")
        }
        eligible = [r["path"] for r in self.records if r["change"] != "unchanged" and self.pair(r["path"], elf=True)]
        return {
            "format_version": 1,
            "comparison": "artifacts",
            "inputs": {"old": self.inputs[0], "new": self.inputs[1]},
            "summary": summary,
            "elf_pairs": eligible,
            "changes": self.records,
            "analyses": list(self.analyses.values()),
            "providers": [asdict(a.provider) for a in self.archives],
            "may_fetch": any(a.provider.may_fetch for a in self.archives),
            "notes": [
                "Local CAS compares content, types, executable flags and link targets. Full modes and owners are unavailable."
            ] if self.cas_options is not None else [
                "Content hashes, types, modes, numeric owners and link targets are compared; timestamps and extended attributes are not.",
                "Only the selected artifacts are exported; dependencies and integration commands are excluded.",
            ],
        }

    def analyze(self, tool, path=None, *, html=None):
        with self.operation():
            if tool not in ("abidiff", "diffoscope", "bloaty"):
                raise ValueError("Unknown analyzer: " + tool)
            if not self.loaded:
                raise ValueError("Load artifacts before analyzing files")
            if path is None and self.cas_options is not None:
                raise ValueError("CAS analysis requires --path")
            if path is not None:
                path = archive_name(path)
            if tool in ("abidiff", "bloaty") and (path is None or not self.pair(path, elf=True)):
                raise ValueError(tool + " requires a regular ELF file on both sides")
            if path is not None and not self.pair(path):
                raise ValueError("Selected-file analysis requires a regular file on both sides")
            result = {
                "tool": tool,
                "path": path,
                "status": "unavailable",
                "exit_code": None,
                "stdout": "",
                "stderr": "",
                "truncated": False,
                "note": (
                    ABI_NOTE
                    if tool == "abidiff"
                    else (
                        "Bloaty size attribution depends on available symbols/debug info; VM size is not RSS. Exit 0 means analyzed, not unchanged."
                        if tool == "bloaty"
                        else "diffoscope detail depends on installed comparators; report limits apply."
                    )
                ),
            }
            executable = shutil.which(tool)
            if executable is None:
                result["stderr"] = f"{tool} is not installed or is not on PATH"
                self.analyses[tool, path] = result
                return result
            try:
                for archive in self.archives:
                    archive.check()
                if path is None:
                    inputs = [a.archive.path for a in self.archives]
                else:
                    inputs = [
                        a.materialize(path, self.root / side) for a, side in zip(self.archives, ("before", "after"))
                    ]
                if tool == "bloaty":
                    args = [executable, "-d", self.bloaty_sources, "-n", "30", str(inputs[1]), "--", str(inputs[0])]
                elif tool == "abidiff":
                    args = [executable, "--no-default-suppression"]
                    for side, dirs in enumerate(self.debug, 1):
                        for directory in dirs:
                            args += [f"--debug-info-dir{side}", str(Path(directory).resolve())]
                    for suppression in self.suppressions:
                        args += ["--suppressions", str(Path(suppression).resolve())]
                else:
                    args = [
                        executable,
                        "--text",
                        "-",
                        "--text-color",
                        "never",
                        "--no-progress",
                        "--diff-context",
                        "3",
                        "--max-text-report-size",
                        str(self.report_limit),
                        "--max-report-size",
                        str(self.report_limit),
                    ]
                    if html:
                        args += ["--html", str(self.root / "diffoscope.html"), "--output-empty"]
                if tool != "bloaty":
                    args += [str(p) for p in inputs]
                execution = self.runner(args, timeout=self.timeout, limit=self.report_limit)
                code = execution.returncode
                if execution.timed_out:
                    status = "timeout"
                elif tool == "bloaty":
                    status = "analyzed" if code == 0 else "error"
                elif tool == "abidiff":
                    status = (
                        "error"
                        if code not in (0, 4, 12)
                        else "incompatible" if code == 12 else "changed" if code == 4 else "no_reported_change"
                    )
                else:
                    status = "no_reported_change" if code == 0 else "changed" if code == 1 else "error"
                result.update(
                    status=status,
                    exit_code=code,
                    stdout=execution.stdout,
                    stderr=execution.stderr,
                    truncated=execution.truncated,
                    command=args,
                )
                if html and status not in ERROR_STATUSES:
                    destination = Path(html).absolute()
                    with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as stream:
                        temporary = Path(stream.name)
                        try:
                            with (self.root / "diffoscope.html").open("rb") as source:
                                shutil.copyfileobj(source, stream)
                            stream.flush()
                            os.fsync(stream.fileno())
                            check_cancelled(self.cancelled)
                            os.replace(temporary, destination)
                        finally:
                            temporary.unlink(missing_ok=True)
                    result["html_report"] = str(destination)
                replacements = [
                    (str(p), ("before/" if i == 0 else "after/") + (path or "artifact.tar"))
                    for i, p in enumerate(inputs)
                ]
                replacements.append((str(self.root / "diffoscope.html"), "<html-report>"))
                for field in ("stdout", "stderr"):
                    for actual, label in replacements:
                        result[field] = result[field].replace(actual, label)
                result["command"] = [
                    next((arg.replace(actual, label) for actual, label in replacements if actual in arg), arg)
                    for arg in args
                ]
            except Cancelled:
                raise
            except (OSError, ValueError, tarfile.TarError) as error:
                result.update(status="error", stderr=str(error))
            self.analyses[tool, path] = result
            return result


def has_artifact_changes(report):
    return any(report["summary"][c] for c in ("added", "removed", "modified")) or any(
        r["status"] in ("changed", "incompatible") for r in report["analyses"]
    )


def has_analysis_errors(report):
    return any(r["status"] in ERROR_STATUSES for r in report["analyses"])


def render_artifacts(report, *, color=False):
    summary = report["summary"]
    lines = [
        f"Artifact files: +{summary['added']} -{summary['removed']} ~{summary['modified']}; ELF pairs: {len(report['elf_pairs'])}"
    ]
    if report.get("providers") and report["providers"][0]["source"] == "cas":
        lines.extend(report["notes"])
    for record in report["changes"][:30]:
        mark = {"added": "+", "removed": "-", "modified": "~", "unchanged": " "}[record["change"]]
        label = f"{mark} {record['path']}" + (" [" + ", ".join(record["fields"]) + "]" if record["fields"] else "")
        code = {"+": "32", "-": "31", "~": "33"}.get(mark)
        lines.append(f"\033[{code}m{label}\033[0m" if color and code else label)
    if len(report["changes"]) > 30:
        lines.append(f"… {len(report['changes']) - 30} more; use --format json or --tui")
    for result in report["analyses"]:
        lines += ["", f"{result['tool']} · {result['path'] or 'whole artifact'}: {result['status']}"]
        output = (result["stdout"] + "\n" + result["stderr"]).strip().splitlines()
        lines += output[:60]
        if len(output) > 60 or result["truncated"]:
            lines.append("[Report abbreviated; use --format json, --tui or --diffoscope-html.]")
        lines.append(result["note"])
    if has_analysis_errors(report):
        lines.append("Requested analysis is incomplete; see analyzer errors above.")
    elif not has_artifact_changes(report):
        lines.append("No differences in the selected comparison.")
    return "\n".join(lines)

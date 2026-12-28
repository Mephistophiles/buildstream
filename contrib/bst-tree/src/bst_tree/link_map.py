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
"""Bind linker map contributions to explicitly supplied archives and output bytes."""

import hashlib
import re
from collections import Counter, defaultdict
from pathlib import Path

from .link_lto import emitted_symbols, resolve
from .link_script import correlate

LIMIT = 64 * 1024 * 1024
_MEMBER = r"(?P<archive>.+\.a)\((?P<member>[^()]+)\)"
_LLD = re.compile(
    r"^\s*[\da-fA-F]+\s+[\da-fA-F]+\s+(?P<size>[\da-fA-F]+)\s+\d+\s+" + _MEMBER + r":\((?P<section>[^()]+)\)\s*$"
)
_GNU = re.compile(r"^\s+(?:(?P<section>\.\S+)\s+)?0x[\da-fA-F]+\s+0x(?P<size>[\da-fA-F]+)\s+" + _MEMBER + r"\s*$")


def digest(path):
    sha = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            sha.update(chunk)
    return sha.hexdigest()


def bounded(stream):
    data = stream.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise ValueError("Evidence exceeds the 64 MiB limit")
    return data


def archive_index(path, *, offsets=None):
    """Hash a regular ar archive as it is scanned. Never open external thin members."""
    names = Counter()
    sha = hashlib.sha256()
    with open(path, "rb") as stream:

        def read(size):
            data = stream.read(size)
            if len(data) != size:
                raise ValueError("Truncated ar archive")
            sha.update(data)
            return data

        if read(8) != b"!<arch>\n":
            raise ValueError("Expected a regular ar archive (thin archives are unsupported)")
        strings = b""
        while first := stream.read(1):
            position = stream.tell() - 1
            sha.update(first)
            header = first + read(59)
            if header[-2:] != b"`\n" or not header[48:58].strip().isdigit():
                raise ValueError("Invalid ar member header")
            size = remaining = int(header[48:58])
            name = header[:16].rstrip()
            if name == b"//":
                if size > LIMIT:
                    raise ValueError("Oversized ar name table")
                strings = read(size)
                remaining = 0
            elif name not in (b"/", b"/SYM64/"):
                if name.startswith(b"/"):
                    offset = int(name[1:])
                    end = strings.find(b"/\n", offset)
                    if offset < 0 or end < 0 or (offset and strings[offset - 1 : offset] != b"\n"):
                        raise ValueError("Invalid GNU ar member name")
                    name = strings[offset:end]
                elif name.startswith(b"#1/"):
                    length = int(name[3:])
                    if not 0 < length <= min(size, 65536):
                        raise ValueError("Invalid BSD ar member name")
                    name = read(length).rstrip(b"\0")
                    remaining -= length
                else:
                    name = name.removesuffix(b"/")
                member = name.decode()
                names[member] += 1
                if offsets is not None:
                    offsets["header"][position] = member
                    offsets["data"][stream.tell()] = member
            while remaining:
                remaining -= len(read(min(remaining, 1024 * 1024)))
            if size % 2:
                read(1)
    return sha.hexdigest(), names


def sections(data):
    """Recognize non-empty output contributions, excluding load lists and discarded input sections."""
    lines = data.decode().splitlines()
    lld = bool(lines and lines[0].split() == ["VMA", "LMA", "Size", "Align", "Out", "In", "Symbol"])
    active = lld
    previous = None
    for line in lines:
        if not active:
            active = line.strip() == "Linker script and memory map"
            continue
        match = (_LLD if lld else _GNU).match(line)
        if match and int(match["size"], 16):
            section = match["section"] or previous
            if section:
                yield match["archive"], match["member"], section
        previous = line.strip() if re.fullmatch(r" \.\S+", line) else None
    if not active:
        raise ValueError("Expected an ELF LLD or GNU ld linker map")


def _read(path):
    with Path(path).open("rb") as stream:
        return bounded(stream)


def contributions(links, archives, lto=(), scripts=()):
    """An archive is bound by its exact map spelling, never by its basename."""
    resolutions = {}
    script_paths = defaultdict(list)
    outputs = {Path(output) for output, _ in links}
    for output, path in lto:
        if Path(output) not in outputs or Path(output) in resolutions:
            raise ValueError("--lto requires exactly one resolution file per matching --link output")
        resolutions[Path(output)] = path
    for output, path in scripts:
        if Path(output) not in outputs:
            raise ValueError("--script requires a matching --link output")
        script_paths[Path(output)].append(path)
    bindings = {}
    offsets = {}
    evidence = {"lto": [], "scripts": []}
    for name, path in archives:
        if name in bindings:
            raise ValueError(f"Duplicate archive binding: {name}")
        if resolutions:
            offsets[name] = {"header": {}, "data": {}}
        bindings[name] = archive_index(path, offsets=offsets.get(name))
    outputs = set()
    rows = []
    for output, map_path in links:
        result = digest(output)
        if result in outputs:
            raise ValueError(f"Multiple maps for output digest {result}")
        outputs.add(result)
        data = _read(map_path)
        map_hash = hashlib.sha256(data).hexdigest()
        members = defaultdict(set)
        for name, member, section in sections(data):
            members[name, member].add(section)
        key = Path(output)
        common = {"output_sha256": result, "map_sha256": map_hash}
        lto_symbols = defaultdict(set)
        if key in resolutions:
            raw = _read(resolutions[key])
            resolution_hash = hashlib.sha256(raw).hexdigest()
            for item in resolve(raw, emitted_symbols(data), offsets):
                name, member = item["archive"], item["member"]
                sha, names = bindings.get(name, (None, {}))
                if sha is not None and not names.get(member):
                    raise ValueError(f"LTO member absent from supplied archive: {name}({member})")
                if item["status"] == "emitted":
                    if names[member] > 1:
                        item["status"] = "ambiguous"
                    else:
                        lto_symbols[name, member].add(item["symbol"])
                        members[name, member].update(item["sections"])
                evidence["lto"].append({**common, "resolution_sha256": resolution_hash, "archive_sha256": sha, **item})
        elif re.search(rb"lto\.tmp:|\.lto\.|\.ltrans\d+\.ltrans\.o", data):
            evidence["lto"].append({**common, "status": "missing-resolution"})
        start = len(rows)
        for (name, member), seen in sorted(members.items()):
            sha, names = bindings.get(name, (None, {}))
            if sha is not None and not names.get(member):
                raise ValueError(f"Member absent from supplied archive: {name}({member})")
            status = "unbound" if sha is None else "ambiguous" if names[member] > 1 else "matched"
            rows.append(
                {
                    "archive": name,
                    "member": member,
                    "sections": sorted(seen),
                    "archive_sha256": sha,
                    **common,
                    "status": status,
                }
            )
            if (name, member) in lto_symbols:
                rows[-1]["lto_symbols"] = sorted(lto_symbols[name, member])
        for path in script_paths[key]:
            raw = _read(path)
            evidence["scripts"].append(
                {**common, "script_sha256": hashlib.sha256(raw).hexdigest(), "inputs": correlate(raw, rows[start:])}
            )
    rows.sort(key=lambda row: (row["output_sha256"], row["archive"], row["member"]))
    for records in evidence.values():
        records.sort(key=lambda row: (row["output_sha256"], row.get("script_sha256", ""), row.get("symbol", "")))
    return rows, evidence

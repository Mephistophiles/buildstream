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
"""Join LTO plugin resolutions to symbols actually emitted in a linker map."""

import posixpath
import re
from collections import Counter, defaultdict

_LLVM_ARCHIVE = re.compile(r"(.+\.a)\(([^()]+?)(?: at (\d+))?\)")
_GCC_ARCHIVE = re.compile(r"(.+\.a)@0x([\da-fA-F]+)")
_LLD_ROW = re.compile(r"^\s*([\da-fA-F]+)\s+[\da-fA-F]+\s+([\da-fA-F]+)\s+\d+\s+(.+)$")
_GNU_INPUT = re.compile(r"^\s+(?:(\.\S+)\s+)?0x([\da-fA-F]+)\s+0x([\da-fA-F]+)\s+(.+)$")
_GNU_SYMBOL = re.compile(r"^\s+0x([\da-fA-F]+)\s+(\S+)$")


def emitted_symbols(data):
    """Only keep symbols within a nonempty LTO-generated input section."""
    lines = data.decode().splitlines()
    lld = lines[0].split() == ["VMA", "LMA", "Size", "Align", "Out", "In", "Symbol"]
    active = lld
    symbols = defaultdict(list)
    section = previous = None
    for line in lines:
        if not active:
            active = line.strip() == "Linker script and memory map"
            continue
        if lld:
            row = _LLD_ROW.match(line)
            if not row:
                section = None
                continue
            address, size, label = row.groups()
            obj, sep, name = label.rpartition(":(")
            if sep or label.startswith("."):
                section = None
                if sep and (obj == "lto.tmp" or ".lto." in obj) and name.endswith(")"):
                    obj_name = obj
                    section = name[:-1]
                    start, length = int(address, 16), int(size, 16)
                continue
            if not int(size, 16):
                continue
        else:
            row = _GNU_INPUT.match(line)
            if row:
                name, address, size, obj = row.groups()
                obj_name = obj
                section = (name or previous) if re.search(r"\.ltrans\d+\.ltrans\.o$", obj) else None
                start, length = int(address, 16), int(size, 16)
                previous = None
                continue
            previous = line.strip() if re.fullmatch(r" \.\S+", line) else None
            row = _GNU_SYMBOL.match(line)
            if not row:
                section = None
                continue
            address, label = row.groups()
        if section and start <= int(address, 16) < start + length:
            symbols[label].append((section, obj_name))
    return symbols


def _llvm(lines, offsets):
    module = None
    for line in lines:
        if not line.startswith("-r="):
            module = line
            continue
        if not module or not line.startswith(f"-r={module},"):
            raise ValueError("Invalid LLVM LTO resolution module")
        symbol, sep, flags = line[len(module) + 4 :].rpartition(",")
        if not sep or not symbol or not re.fullmatch("p?l?x?r?", flags):
            raise ValueError("Invalid LLVM LTO symbol resolution")
        match = _LLVM_ARCHIVE.fullmatch(module)
        source = None
        if match:
            name, member, offset = match.groups()
            if offset and name in offsets and offsets[name]["header"].get(int(offset)) != member:
                raise ValueError("LLVM LTO archive offset does not match the supplied member")
            source = name, member, module
        yield source, symbol, "p" in flags, "r" in flags


def _gcc(lines, offsets):
    # GCC uses the member data offset, LLVM uses the archive header offset.
    rows = iter(lines)
    for _ in range(int(next(rows))):
        module, count = next(rows, "").rsplit(maxsplit=1)
        if not count.isdecimal():
            raise ValueError("Invalid GCC LTO symbol count")
        source = None
        match = _GCC_ARCHIVE.fullmatch(module)
        if match:
            name, offset = match.groups()
            member = offsets.get(name, {}).get("data", {}).get(int(offset, 16))
            if name in offsets and member is None:
                raise ValueError("GCC LTO archive offset does not match a member")
            source = name, member, None
        for _ in range(int(count)):
            _, _, resolution, symbol = next(rows, "").split(maxsplit=3)
            prevailing = resolution in {"PREVAILING_DEF", "PREVAILING_DEF_IRONLY", "PREVAILING_DEF_IRONLY_EXP"}
            yield source, symbol, prevailing, False
    if next(rows, None) is not None:
        raise ValueError("Unexpected GCC LTO resolution rows")


def _consistent_object(module, obj):
    if module is None or obj == "lto.tmp" or re.search(r"\.lto(?:\.\d+)?\.o$", obj):
        return True
    # ThinLTO keeps the input directory and inserts OUTPUT.lto. before the module name.
    directory, name = posixpath.split(posixpath.normpath(module))
    actual, filename = posixpath.split(posixpath.normpath(obj))
    return actual == directory and filename.endswith(".lto." + name + ".o")


def resolve(data, symbols, offsets):
    lines = [line.strip() for line in data.decode().splitlines() if line.strip()]
    if not lines:
        raise ValueError("Empty LTO resolution file")
    gcc = lines[0].isdecimal()
    definitions = list((_gcc if gcc else _llvm)(lines, offsets))
    if not definitions:
        raise ValueError("Expected LLVM resolution.txt or GCC .res")
    counts = Counter(symbol for _, symbol, prevailing, _ in definitions if prevailing)
    for source, symbol, prevailing, redefined in definitions:
        if source is None or not prevailing:
            continue
        name, member, module = source
        rows = symbols.get(symbol, [])
        sections = [section for section, _ in rows]
        if redefined:
            status = "redefined"
        elif not sections:
            status = "not-observed"
        elif len(sections) != 1 or counts[symbol] != 1 or not _consistent_object(module, rows[0][1]):
            status = "ambiguous"
        elif name not in offsets:
            status = "unbound"
        else:
            status = "emitted"
        yield {"archive": name, "member": member, "symbol": symbol, "sections": sections, "status": status}

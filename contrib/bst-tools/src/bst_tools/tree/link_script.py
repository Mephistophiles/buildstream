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
"""Read GNU-style library scripts without evaluating expressions or opening named inputs."""

import re
from collections import defaultdict

_TOKEN = re.compile(r'\s+|/\*.*?\*/|\#[^\n]*|"[^"]*"|[(),;{}]|(?:[^\s(),;{}"/]|/(?!\*))+', re.DOTALL)


def _tokens(text):
    pos = 0
    while pos < len(text):
        token = _TOKEN.match(text, pos)
        if not token:
            raise ValueError("Malformed linker script token")
        pos = token.end()
        value = token[0]
        if not value.isspace() and not value.startswith(("/*", "#")) and value not in (",", ";"):
            yield value


_DIRECTIVES = ("GROUP", "INPUT", "AS_NEEDED", "SEARCH_DIR", "OUTPUT_FORMAT", "OUTPUT_ARCH", "TARGET", "ENTRY")
_LAYOUT = {"SECTIONS", "MEMORY", "PHDRS", "VERSION"}


def valid_directives(names):
    if len(names) == 1 and (names[0] == "INCLUDE" or names[0] in _LAYOUT):
        return True
    return (
        0 < len(names) <= 64
        and names[-1] in ("GROUP", "INPUT", "AS_NEEDED", "SEARCH_DIR")
        and all(name in _DIRECTIVES for name in names)
    )


def _skip_layout(tokens):
    if next(tokens, None) != "{":
        raise ValueError("Expected a linker script layout block")
    depth = 1
    for token in tokens:
        if token == "{":
            depth += 1
        elif token == "}":
            depth -= 1
            if depth == 0:
                return
    raise ValueError("Unterminated linker script layout block")


def inputs(data):
    """Preserve grouping and conditional inputs. No host library search or INCLUDE expansion."""
    tokens = iter(_tokens(data.decode()))
    stack = []
    for token in tokens:
        if token == ")":
            if not stack:
                raise ValueError("Unbalanced linker script")
            stack.pop()
        elif token in _LAYOUT and not stack:
            _skip_layout(tokens)
            yield token, [token]
        elif token in _DIRECTIVES:
            if next(tokens, None) != "(" or len(stack) >= 64:
                raise ValueError("Invalid linker script directive")
            stack.append(token)
        elif token == "INCLUDE" and not stack:
            name = next(tokens, None)
            if not name or name in ("(", ")"):
                raise ValueError("Expected linker script INCLUDE name")
            yield name.strip('"'), ["INCLUDE"]
        elif not stack or token in ("(", "{", "}"):
            raise ValueError(f"Unsupported linker script directive {token!r}")
        elif stack[-1] in ("GROUP", "INPUT", "AS_NEEDED", "SEARCH_DIR"):
            yield token.strip('"'), list(stack)
    if stack:
        raise ValueError("Unterminated linker script directive")


def correlate(data, members):
    """A script can name a candidate. Only independent map evidence establishes contribution."""
    return correlate_inputs(inputs(data), members)


def correlate_inputs(pairs, members):
    """Also used to verify saved script evidence without reopening the script."""
    mapped = defaultdict(list)
    for row in members:
        if row["status"] == "matched":
            mapped[row["archive"].removeprefix("./")].append(row)
    result = []
    for name, directives in pairs:
        if not name or "\0" in name:
            raise ValueError("Invalid linker script input")
        candidates = mapped.get(name.removeprefix("./"), [])
        if (
            directives[-1] in _LAYOUT
            or directives[-1] in ("INCLUDE", "SEARCH_DIR")
            or name.startswith(("-l", "=", "$"))
        ):
            status = "unresolved"
        elif not candidates:
            status = "not-observed"
        elif len({row["archive"] for row in candidates}) > 1:
            status = "ambiguous"
        else:
            status = "matched"
        row = {"input": name, "directives": directives, "status": status}
        if status == "matched":
            row.update(archive_sha256=candidates[0]["archive_sha256"], members=sorted(r["member"] for r in candidates))
        result.append(row)
    if not result:
        raise ValueError("Expected a linker script with input directives")
    return result


def match_dynamic(scripts, requirements, files, transforms):
    """Match exact image paths only in the consumer's independently resolved ELF contexts."""
    if not scripts:
        return
    by_input = defaultdict(list)
    for script in scripts:
        for item in script["inputs"]:
            if item["status"] == "not-observed":
                by_input[script["output_sha256"], item["input"]].append(item)
    origins = {step["after"]: step["before"] for step in transforms if step["status"] == "matched"}
    for index, row in enumerate(requirements):
        if row["kind"] != "needed" or row["status"] != "resolved":
            continue
        sha = files[row["consumer"]]["sha256"]
        candidate = row["candidates"][0]
        # _provider validated the entire lookup, including symlinked directories.
        paths = {candidate["path"], row["searched"][-1]}
        while sha:
            for path in paths:
                for item in by_input.get((sha, path), ()):
                    item["status"] = "resolved"
                    item.setdefault("requirements", []).append(index)
            sha = origins.get(sha)

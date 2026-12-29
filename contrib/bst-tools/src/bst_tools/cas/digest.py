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
"""Parse canonical REAPI blob references without loading protobuf or the index."""

import re


def digest_parts(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}/(?:0|[1-9][0-9]*)", value):
        raise ValueError("Expected SHA-256 CAS digest HASH/SIZE, got: " + repr(value))
    digest, size = value.split("/")
    if int(size) > 2**63 - 1:
        raise ValueError("CAS digest size exceeds int64")
    return digest, int(size)

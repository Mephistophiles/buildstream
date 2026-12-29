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
"""SPDX 2.3 projection of the shipped files in a bst-sbom report."""

import hashlib
import json
import os
from collections import defaultdict
from datetime import datetime, timezone

DOCUMENT = "SPDXRef-DOCUMENT"
IMAGE = "SPDXRef-Image"


def _created():
    epoch = os.environ.get("SOURCE_DATE_EPOCH")
    try:
        now = datetime.now(timezone.utc) if epoch is None else datetime.fromtimestamp(int(epoch), timezone.utc)
    except (ValueError, OverflowError, OSError) as exc:
        raise ValueError("Invalid SOURCE_DATE_EPOCH") from exc
    return now.strftime("%Y-%m-%dT%H:%M:%SZ")


def _relationship(source, kind, target, comment):
    return {"spdxElementId": source, "relationshipType": kind, "relatedSpdxElement": target, "comment": comment}


def export_spdx(report, native):
    inventory = report["inventory_sha256"]
    ids = {}
    files = []
    hashes = []
    relationships = [_relationship(DOCUMENT, "DESCRIBES", IMAGE, f"bst-sbom inventory SHA-256 {inventory}")]
    for index, row in enumerate(report["files"]):
        if row["type"] not in ("file", "hardlink"):
            continue
        path = row["path"]
        identifier = "SPDXRef-File-" + hashlib.sha256(path.encode()).hexdigest()
        ids[path] = identifier
        hashes.append(row["sha1"])
        files.append(
            {
                "SPDXID": identifier,
                "fileName": "." + path,
                "checksums": [
                    {"algorithm": "SHA1", "checksumValue": row["sha1"]},
                    {"algorithm": "SHA256", "checksumValue": row["sha256"]},
                ],
                "licenseConcluded": "NOASSERTION",
                "copyrightText": "NOASSERTION",
            }
        )
        relationships.append(_relationship(IMAGE, "CONTAINS", identifier, f"bst-sbom #/files/{index}"))

    # Keep transitive claims scoped to the audited root even when two roots
    # resolve the same consumer's SONAME to different libraries.
    evidence = defaultdict(list)
    for index, row in enumerate(report["requirements"]):
        if row["status"] == "resolved":
            root, provider = row["root"], row["candidates"][0]["path"]
            if root != provider:
                evidence[root, provider].append(f"#/requirements/{index}")
    for (root, provider), refs in sorted(evidence.items()):
        relationships.append(_relationship(ids[root], "DEPENDS_ON", ids[provider], "bst-sbom " + ", ".join(refs)))

    coverage = report["coverage"]
    omitted = len(report["files"]) - len(files)
    package = {
        "name": "BuildStream image",
        "SPDXID": IMAGE,
        "primaryPackagePurpose": "ARCHIVE",
        "downloadLocation": "NOASSERTION",
        "supplier": "NOASSERTION",
        "licenseConcluded": "NOASSERTION",
        "licenseDeclared": "NOASSERTION",
        "copyrightText": "NOASSERTION",
        "filesAnalyzed": bool(files),
        "comment": (
            f"Regular files and hardlinks only. {omitted} other entries in bst-sbom. "
            f"Unaudited ELF roots {len(coverage['unaudited'])}, unresolved requirements {coverage['unresolved']}, "
            f"Ambiguous outputs {coverage.get('ambiguous_outputs', 0)}, LTO gaps {coverage.get('lto_gaps', 0)}, "
            f"script gaps {coverage.get('script_gaps', 0)}. "
            f"ELF coverage complete {bool(coverage['elf'] and coverage['elf']['complete'] and not coverage['unaudited'])}."
        ),
    }
    if files:
        verification = hashlib.sha1("".join(sorted(hashes)).encode(), usedforsecurity=False)
        package["packageVerificationCode"] = {"packageVerificationCodeValue": verification.hexdigest()}
    document = {
        "comment": (
            f"bst-sbom v1 native SHA-256 {hashlib.sha256(native).hexdigest()} ({len(native)} bytes). "
            "Relationship JSON pointers refer to this record. See #/coverage for evidence limits."
        ),
        "spdxVersion": "SPDX-2.3",
        "dataLicense": "CC0-1.0",
        "SPDXID": DOCUMENT,
        "name": "bst-sbom-" + inventory,
        "creationInfo": {"creators": ["Tool: bst-sbom"], "created": _created()},
        "packages": [package],
        "relationships": relationships,
    }
    if files:
        document["files"] = files
    # Identical files may carry different evidence. Bind the namespace to the entire export.
    key = hashlib.sha256(json.dumps(document, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    document["documentNamespace"] = "https://spdx.org/spdxdocs/bst-sbom-" + key
    return document

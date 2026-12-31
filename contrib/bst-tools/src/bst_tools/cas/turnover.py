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
"""Compare complete local observations offline, retaining just two file sets."""

import fnmatch
import json
import sqlite3
from contextlib import closing
from itertools import groupby

from bst_tools.core.json_input import Budget

from . import bindings, observation

MAX_CAPTURES = 1024
MAX_INPUT = 8 * 1024**3
MAX_CELLS = 50_000
MAX_CHANGES = 100_000
MAX_MEMBERSHIPS = 20_000_000
SORT = {
    "incoming": "incoming_bytes",
    "new": "new_bytes",
    "present": "present",
    "keys": "distinct_keys",
    "changed": "changed_keys",
    "exclusive": "peak_exclusive_bytes",
}

_SCHEMA = (
    observation.STAGING_SCHEMA
    + """
CREATE TABLE previous_refs(element TEXT, alias TEXT, key TEXT, files TEXT, buildtree TEXT,
                           PRIMARY KEY(element,alias)) WITHOUT ROWID;
CREATE TABLE facts(slot INTEGER, element TEXT, kind TEXT, value BLOB, size INTEGER, sole TEXT,
                   PRIMARY KEY(slot,element,kind,value)) WITHOUT ROWID;
CREATE TABLE history(element TEXT, key TEXT, segment INTEGER, PRIMARY KEY(element,key)) WITHOUT ROWID;
CREATE TABLE packages(element TEXT PRIMARY KEY, present INTEGER, peak INTEGER) WITHOUT ROWID;
CREATE TABLE deltas(element TEXT, seq INTEGER, added_bytes INTEGER, lost_bytes INTEGER, retained_bytes INTEGER,
                    added_keys INTEGER, lost_keys INTEGER, returned_keys INTEGER, added_refs INTEGER, lost_refs INTEGER,
                    new_sole_bytes INTEGER, new_shared_bytes INTEGER, already_present_bytes INTEGER,
                    changed_keys INTEGER, binding_detail TEXT,
                    PRIMARY KEY(element,seq)) WITHOUT ROWID;
CREATE INDEX by_sequence ON deltas(seq);
"""
)

# Empty element is reserved for the global union of file hashes. Ref and key
# names belong to packages, so their global counts are sums over owners.
_DELTA = """
INSERT INTO deltas
WITH changes AS (
  SELECT element,kind,value,max(size) AS bytes,
         max(slot=:old) AS was, max(slot=:new) AS now
  FROM facts GROUP BY element,kind,value
), classified AS (
  SELECT c.*,
    CASE WHEN c.kind='file' AND NOT c.was THEN
      CASE WHEN old.value IS NOT NULL THEN 'present'
           WHEN current.sole IS NOT NULL THEN 'sole' ELSE 'shared' END
    END AS arrival
  FROM changes c
  LEFT JOIN facts old ON old.slot=:old AND old.element='' AND old.kind='file'
                     AND old.value=c.value AND c.kind='file' AND NOT c.was
  LEFT JOIN facts current ON current.slot=:new AND current.element='' AND current.kind='file'
                         AND current.value=c.value AND c.kind='file' AND NOT c.was
)
SELECT element,:seq,
 sum(CASE WHEN kind='file' AND NOT was THEN bytes ELSE 0 END),
 sum(CASE WHEN kind='file' AND NOT now THEN bytes ELSE 0 END),
 sum(CASE WHEN kind='file' AND was AND now THEN bytes ELSE 0 END),
 sum(kind='key' AND NOT was), sum(kind='key' AND NOT now),
 sum(CASE WHEN kind='key' AND NOT was THEN EXISTS (
   SELECT 1 FROM history h WHERE h.element=classified.element AND h.key=classified.value AND h.segment=:segment
 ) ELSE 0 END),
 sum(kind='ref' AND NOT was), sum(kind='ref' AND NOT now),
 sum(CASE WHEN arrival='sole' THEN bytes ELSE 0 END),
 sum(CASE WHEN arrival='shared' THEN bytes ELSE 0 END),
 sum(CASE WHEN arrival='present' THEN bytes ELSE 0 END), 0, NULL
FROM classified GROUP BY element
"""


def _snapshot(db, slot, expected):
    # Bound fan-out before expanding a small list of aliases into many file sets.
    count = db.execute("""
        SELECT coalesce(sum(owners * members),0) FROM trees
        JOIN (SELECT root,count(*) AS owners FROM roots GROUP BY root) USING(root)
        JOIN (SELECT tree,count(*) AS members FROM files GROUP BY tree) ON tree=id
    """).fetchone()[0]
    if count > MAX_MEMBERSHIPS:
        raise ValueError("Observation exceeds package file membership limit")
    db.execute(
        """INSERT OR IGNORE INTO facts(slot,element,kind,value,size)
           SELECT ?,element,'file',hash,size FROM roots JOIN trees USING(root) JOIN files ON tree=id""",
        (slot,),
    )
    db.execute("DROP TABLE roots")
    db.execute("INSERT INTO facts(slot,element,kind,value,size) SELECT ?,element,'ref',alias,0 FROM refs", (slot,))
    db.execute(
        "INSERT OR IGNORE INTO facts(slot,element,kind,value,size) SELECT ?,element,'key',key,0 FROM refs WHERE key IS NOT NULL",
        (slot,),
    )
    # One row per digest. Its sole owner is known only after collapsing
    # paths, trees and aliases within each package. Reuse this grouping for
    # both peak exclusive size and the next interval's global lookup.
    db.execute(
        """INSERT INTO facts
           SELECT ?,'','file',value,max(size),CASE WHEN count(*)=1 THEN min(element) END
           FROM facts WHERE slot=? AND kind='file' GROUP BY value""",
        (slot, slot),
    )
    db.execute(
        """
        INSERT INTO packages
        WITH exclusive AS (
            SELECT sole AS element,sum(size) AS total FROM facts
            WHERE slot=? AND element='' AND sole IS NOT NULL GROUP BY sole
        )
        SELECT element,1,coalesce(total,0) FROM (SELECT DISTINCT element FROM refs)
        LEFT JOIN exclusive USING(element) WHERE true
        ON CONFLICT(element) DO UPDATE SET present=present+1,peak=max(peak,excluded.peak)
    """,
        (slot,),
    )
    actual = db.execute("SELECT coalesce(sum(size),0) FROM facts WHERE slot=? AND element=''", (slot,)).fetchone()[0]
    if actual != expected:
        raise ValueError("Inconsistent observation byte total")


def _binding_changes(db, sequence, scope):
    """Reuse the inventory comparison on one package at a time, before filtering."""
    # The existing delta already counts key and ref arrivals and losses.
    fields = (
        "changed_keys",
        "files_changed_keys",
        "buildtree_changed_keys",
        "buildtree_only_keys",
        "pairing_only_keys",
        "same_output_keys",
        "rebound_refs",
    )
    empty = bindings.changes({}, {}, scope)
    totals = {field: empty[field] for field in fields}
    records = db.execute("""
        SELECT element,0,alias,key,files,buildtree FROM previous_refs
        UNION ALL SELECT element,1,alias,key,files,buildtree FROM refs
        ORDER BY element
    """)
    for package, group in groupby(records, lambda row: row[0]):
        sides = {}, {}
        for _, side, alias, key, files, build in group:
            if len(sides[side]) >= bindings.MAX_REFS:
                raise ValueError("Too many aliases for one observed package")
            sides[side][alias] = key, files, build
        if sides[0] == sides[1]:
            continue
        change = bindings.changes(*sides, scope)
        detail = {field: change[field] for field in fields if change[field]}
        if not detail:
            continue
        for field, count in detail.items():
            totals[field] += count
        if change["changed_key_examples"]:
            detail["changed_key_examples"] = change["changed_key_examples"]
        changed_keys = detail.pop("changed_keys", 0)
        db.execute(
            "UPDATE deltas SET changed_keys=?,binding_detail=? WHERE element=? AND seq=?",
            (changed_keys, json.dumps(detail), package, sequence),
        )
    return totals


def _interval(db, previous, current, slot, segment, scope):
    before, after = previous["sequence"], current["sequence"]
    if after <= before or current["started_ns"] < previous["finished_ns"]:
        raise ValueError("Duplicate, reversed or overlapping observations")
    gap = after - before - 1
    delta = None
    if not gap:
        db.execute(_DELTA, {"seq": after, "old": 1 - slot, "new": slot, "segment": segment})
        delta = dict(
            db.execute(
                """
            SELECT coalesce(sum(CASE WHEN element='' THEN added_bytes END),0) AS added_bytes,
                   coalesce(sum(CASE WHEN element='' THEN lost_bytes END),0) AS lost_bytes,
                   coalesce(sum(CASE WHEN element='' THEN retained_bytes END),0) AS retained_bytes,
                   coalesce(sum(CASE WHEN element='' THEN new_sole_bytes END),0) AS new_sole_bytes,
                   coalesce(sum(CASE WHEN element='' THEN new_shared_bytes END),0) AS new_shared_bytes,
                   coalesce(sum(added_keys),0) AS added_keys, coalesce(sum(lost_keys),0) AS lost_keys,
                   coalesce(sum(returned_keys),0) AS returned_keys,
                   coalesce(sum(added_refs),0) AS added_refs, coalesce(sum(lost_refs),0) AS lost_refs
            FROM deltas WHERE seq=?
        """,
                (after,),
            ).fetchone()
        )
        delta.update(_binding_changes(db, after, scope))
        delta["new_bytes"] = delta["new_sole_bytes"] + delta["new_shared_bytes"]
        delta["already_present_bytes"] = 0
        if delta["new_bytes"] != delta["added_bytes"]:
            raise ValueError("Inconsistent global file arrivals")
    return {"from_sequence": before, "to_sequence": after, "missing": gap, "delta": delta}


def _ranking(db, intervals, pattern, sort, top, *, details=True):
    known = sum(i["delta"] is not None for i in intervals)
    db.create_function("matches", 1, lambda name: fnmatch.fnmatchcase(name, pattern))
    matched = db.execute("SELECT count(*) FROM packages WHERE matches(element)").fetchone()[0]
    if min(matched, top if top is not None else matched) * len(intervals) > MAX_CELLS:
        raise ValueError("Too many package intervals to display. Use --top or --pattern")
    rows = []
    for package in db.execute(
        f"""
        SELECT p.element,p.present,p.peak AS peak_exclusive_bytes,
          (SELECT count(*) FROM history h WHERE h.element=p.element) AS distinct_keys,
          coalesce(sum(d.added_bytes),0) AS incoming_bytes,
          coalesce(sum(d.new_sole_bytes+d.new_shared_bytes),0) AS new_bytes,
          coalesce(sum(d.new_sole_bytes),0) AS new_sole_bytes,
          coalesce(sum(d.new_shared_bytes),0) AS new_shared_bytes,
          coalesce(sum(d.already_present_bytes),0) AS already_present_bytes,
          coalesce(sum(d.lost_keys),0) AS lost_keys,
          coalesce(sum(d.changed_keys),0) AS changed_keys
        FROM packages p LEFT JOIN deltas d USING(element)
        WHERE matches(p.element) GROUP BY p.element ORDER BY {SORT[sort]} DESC,p.element LIMIT ?
    """,
        (min(top, matched) if top is not None else -1,),
    ):
        row = dict(package)
        if not known:
            for field in (
                "incoming_bytes",
                "new_bytes",
                "new_sole_bytes",
                "new_shared_bytes",
                "already_present_bytes",
                "lost_keys",
                "changed_keys",
            ):
                row[field] = None
        rows.append(row)
        if not details:
            continue
        changes = {}
        for record in db.execute("SELECT * FROM deltas WHERE element=?", (row["element"],)):
            change = dict(record)
            del change["element"]
            if detail := change.pop("binding_detail"):
                change.update(json.loads(detail))
            change["new_bytes"] = change["new_sole_bytes"] + change["new_shared_bytes"]
            changes[change.pop("seq")] = change
        # A package absent at both ends has no facts, hence a known zero delta.
        row["deltas"] = []
        for pair in intervals:
            if pair["delta"] is None:
                row["deltas"].append(None)
                continue
            # Preserve unavailable tree kinds even for an absent package.
            values = {k: None if v is None else 0 for k, v in pair["delta"].items()}
            values.update(changes.get(pair["to_sequence"], {}))
            row["deltas"].append(values)
    return {"matched": matched, "rows": rows, "known_intervals": known}


def _key_changes(db, before, after):
    return db.execute(
        """SELECT element,value FROM facts WHERE slot=? AND kind='key'
           EXCEPT SELECT element,value FROM facts WHERE slot=? AND kind='key'""",
        (before, after),
    )


def _evidence(db, pair, slot, requested, remaining):
    """Expose exact changes before recycling the older slot. No file sets escape SQLite."""
    if pair["missing"]:
        return remaining
    before, after = pair["from_sequence"], pair["to_sequence"]
    pair["arrivals"] = []
    pair["lost"] = []
    pair["arrived"] = []
    pair["observed"] = set()
    for row in db.execute(
        """SELECT element AS package,added_bytes,lost_bytes,new_sole_bytes,new_shared_bytes,
                  new_sole_bytes+new_shared_bytes AS new_bytes,already_present_bytes
           FROM deltas WHERE seq=? AND element<>'' AND added_bytes>0 ORDER BY element""",
        (after,),
    ):
        pair["arrivals"].append(dict(row))
        remaining -= 1
        if remaining < 0:
            raise ValueError("Cache pressure change limit exceeded")
    for field, a, b in (("lost", 1 - slot, slot), ("arrived", slot, 1 - slot)):
        for package, key in _key_changes(db, a, b):
            remaining -= 1
            if remaining < 0:
                raise ValueError("Cache pressure change limit exceeded")
            pair[field].append((package, key))
    pair["unkeyed"] = {row[0] for row in db.execute("SELECT DISTINCT element FROM facts WHERE kind='unkeyed'")}
    remaining -= len(pair["unkeyed"])
    if remaining < 0:
        raise ValueError("Cache pressure change limit exceeded")
    for package, key in requested.get((before, after), ()):
        if db.execute(
            "SELECT 1 FROM facts WHERE slot=? AND element=? AND kind='key' AND value=?", (slot, package, key)
        ).fetchone():
            pair["observed"].add((package, key))
    return remaining


def pressure_evidence(paths, requested, *, pattern="*", top=10):
    """Resolve all events before selecting the displayed packages."""
    return _replay(paths, pattern=pattern, sort="new", top=top, requested=requested)


def turnover(paths, *, pattern="*", sort="incoming", top=20):
    return _replay(paths, pattern=pattern, sort=sort, top=top)


def _replay(paths, *, pattern=None, sort=None, top=None, requested=None):
    if not 2 <= len(paths) <= MAX_CAPTURES:
        raise ValueError(f"Supply between 2 and {MAX_CAPTURES} ordered observations")
    budget = Budget(MAX_INPUT)
    captures, intervals = [], []
    ids = set()
    segment = 0
    remaining = MAX_CHANGES
    try:
        with closing(sqlite3.connect("")) as db:
            db.row_factory = sqlite3.Row
            db.executescript(_SCHEMA)
            for number, path in enumerate(paths):
                slot = number % 2
                db.execute("DELETE FROM facts WHERE slot=?", (slot,))
                with open(path, "rb") as stream:
                    current = observation.load(db, stream, budget)
                if current["id"] in ids:
                    raise ValueError("Duplicate observation ID")
                ids.add(current["id"])
                source = {k: current.pop(k) for k in observation.IDENTITY}
                if not number:
                    identity = source
                elif source != identity:
                    raise ValueError("Observations must share the same worker, cache, refs root and scope")
                current["unkeyed_refs"] = db.execute("SELECT count(*) FROM refs WHERE key IS NULL").fetchone()[0]
                if requested is not None and current["unkeyed_refs"]:
                    db.execute(
                        "INSERT OR IGNORE INTO facts(slot,element,kind,value,size) SELECT ?,element,'unkeyed','',0 FROM refs WHERE key IS NULL",
                        (slot,),
                    )
                _snapshot(db, slot, current["unique_bytes"])
                if number:
                    pair = _interval(db, captures[-1], current, slot, segment, identity["scope"])
                    if requested is not None:
                        remaining = _evidence(db, pair, slot, requested, remaining)
                    intervals.append(pair)
                    if pair["missing"]:
                        segment += 1
                db.execute("DELETE FROM previous_refs")
                if number + 1 < len(paths):
                    db.execute("INSERT INTO previous_refs SELECT * FROM refs")
                for table in ("refs", "files", "trees"):
                    db.execute(f"DELETE FROM {table}")
                db.execute(
                    """INSERT OR REPLACE INTO history
                              SELECT element,value,? FROM facts WHERE slot=? AND kind='key'""",
                    (segment, slot),
                )
                captures.append(
                    {
                        k: current[k]
                        for k in ("id", "sequence", "started_ns", "finished_ns", "unique_bytes", "unkeyed_refs")
                    }
                )
            if requested is not None:
                ranking = _ranking(db, intervals, pattern, sort, top, details=False)
                ranking["sort"] = sort
                return {**identity, "observations": captures, "intervals": intervals, "ranking": ranking}
            return {
                **identity,
                "sort": sort,
                "observations": captures,
                "intervals": intervals,
                "missing_observations": sum(i["missing"] for i in intervals),
                "packages": db.execute("SELECT count(*) FROM packages").fetchone()[0],
                **_ranking(db, intervals, pattern, sort, top),
            }
    except sqlite3.Error as exc:
        raise ValueError(f"Invalid observation or temporary turnover database error: {exc}") from exc

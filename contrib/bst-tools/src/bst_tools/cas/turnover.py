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
import sqlite3
from contextlib import closing

from bst_tools.core.json_input import Budget

from . import observation

MAX_CAPTURES = 1024
MAX_INPUT = 8 * 1024**3
MAX_CELLS = 50_000
MAX_MEMBERSHIPS = 20_000_000
SORT = {
    "incoming": "incoming_bytes",
    "present": "present",
    "keys": "distinct_keys",
    "exclusive": "peak_exclusive_bytes",
}

_SCHEMA = """
PRAGMA cache_size=-8192;
PRAGMA temp_store=FILE;
PRAGMA foreign_keys=ON;
CREATE TABLE trees(root TEXT PRIMARY KEY, id INTEGER UNIQUE) WITHOUT ROWID;
CREATE TABLE files(tree INTEGER, hash BLOB, size INTEGER, PRIMARY KEY(tree,hash)) WITHOUT ROWID;
CREATE TABLE refs(element TEXT, alias TEXT, key TEXT, files TEXT REFERENCES trees(root),
                  buildtree TEXT REFERENCES trees(root), PRIMARY KEY(element,alias)) WITHOUT ROWID;
CREATE TABLE sizes(hash BLOB PRIMARY KEY, size INTEGER) WITHOUT ROWID;
CREATE TABLE facts(slot INTEGER, element TEXT, kind TEXT, value BLOB, size INTEGER,
                   PRIMARY KEY(slot,element,kind,value)) WITHOUT ROWID;
CREATE TABLE history(element TEXT, key TEXT, segment INTEGER, PRIMARY KEY(element,key)) WITHOUT ROWID;
CREATE TABLE packages(element TEXT PRIMARY KEY, present INTEGER, peak INTEGER) WITHOUT ROWID;
CREATE TABLE deltas(element TEXT, seq INTEGER, added_bytes INTEGER, lost_bytes INTEGER, retained_bytes INTEGER,
                    added_keys INTEGER, lost_keys INTEGER, returned_keys INTEGER, added_refs INTEGER, lost_refs INTEGER,
                    PRIMARY KEY(element,seq)) WITHOUT ROWID;
CREATE INDEX by_sequence ON deltas(seq);
"""

# Empty element is reserved for the global union of file hashes. Ref and key
# names belong to packages, so their global counts are sums over owners.
_DELTA = """
INSERT INTO deltas
WITH changes AS (
  SELECT element,kind,value,max(size) AS bytes,
         max(slot=:old) AS was, max(slot=:new) AS now
  FROM facts GROUP BY element,kind,value
)
SELECT element,:seq,
 sum(CASE WHEN kind='file' AND NOT was THEN bytes ELSE 0 END),
 sum(CASE WHEN kind='file' AND NOT now THEN bytes ELSE 0 END),
 sum(CASE WHEN kind='file' AND was AND now THEN bytes ELSE 0 END),
 sum(kind='key' AND NOT was), sum(kind='key' AND NOT now),
 sum(CASE WHEN kind='key' AND NOT was THEN EXISTS (
   SELECT 1 FROM history h WHERE h.element=changes.element AND h.key=changes.value AND h.segment=:segment
 ) ELSE 0 END),
 sum(kind='ref' AND NOT was), sum(kind='ref' AND NOT now)
FROM changes GROUP BY element
"""


def _snapshot(db, slot, expected):
    # Bound fan-out before expanding a small list of aliases into many file sets.
    db.execute("""CREATE TABLE roots AS
        SELECT element,files AS root FROM refs WHERE files IS NOT NULL
        UNION SELECT element,buildtree FROM refs WHERE buildtree IS NOT NULL""")
    if db.execute("SELECT 1 FROM trees WHERE root NOT IN (SELECT root FROM roots) LIMIT 1").fetchone():
        raise ValueError("Unreferenced observation tree")
    count = db.execute("""
        SELECT coalesce(sum(owners * members),0) FROM trees
        JOIN (SELECT root,count(*) AS owners FROM roots GROUP BY root) USING(root)
        JOIN (SELECT tree,count(*) AS members FROM files GROUP BY tree) ON tree=id
    """).fetchone()[0]
    if count > MAX_MEMBERSHIPS:
        raise ValueError("Observation exceeds package file membership limit")
    db.execute("INSERT OR IGNORE INTO sizes SELECT hash,size FROM files")
    if db.execute("SELECT 1 FROM files f JOIN sizes s USING(hash) WHERE f.size<>s.size LIMIT 1").fetchone():
        raise ValueError("Conflicting sizes for the same file hash")
    db.execute(
        """INSERT OR IGNORE INTO facts
           SELECT ?,element,'file',hash,size FROM roots JOIN trees USING(root) JOIN files ON tree=id""",
        (slot,),
    )
    db.execute("DROP TABLE roots")
    db.execute("INSERT INTO facts SELECT ?,element,'ref',alias,0 FROM refs", (slot,))
    db.execute("INSERT OR IGNORE INTO facts SELECT ?,element,'key',key,0 FROM refs WHERE key IS NOT NULL", (slot,))
    db.execute(
        """
        INSERT INTO packages
        WITH exclusive AS (
            SELECT element,sum(size) AS total FROM (
                SELECT min(element) AS element,max(size) AS size FROM facts
                WHERE slot=? AND kind='file' GROUP BY value HAVING count(*)=1
            ) GROUP BY element
        )
        SELECT element,1,coalesce(total,0) FROM (SELECT DISTINCT element FROM refs)
        LEFT JOIN exclusive USING(element) WHERE true
        ON CONFLICT(element) DO UPDATE SET present=present+1,peak=max(peak,excluded.peak)
    """,
        (slot,),
    )
    db.execute(
        """INSERT OR IGNORE INTO facts
                  SELECT ?,'','file',value,size FROM facts WHERE slot=? AND kind='file'""",
        (slot, slot),
    )
    actual = db.execute("SELECT coalesce(sum(size),0) FROM facts WHERE slot=? AND element=''", (slot,)).fetchone()[0]
    if actual != expected:
        raise ValueError("Inconsistent observation byte total")
    for table in ("refs", "files", "trees"):
        db.execute(f"DELETE FROM {table}")


def _interval(db, previous, current, slot, segment):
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
                   coalesce(sum(added_keys),0) AS added_keys, coalesce(sum(lost_keys),0) AS lost_keys,
                   coalesce(sum(returned_keys),0) AS returned_keys,
                   coalesce(sum(added_refs),0) AS added_refs, coalesce(sum(lost_refs),0) AS lost_refs
            FROM deltas WHERE seq=?
        """,
                (after,),
            ).fetchone()
        )
    return {"from_sequence": before, "to_sequence": after, "missing": gap, "delta": delta}


def _ranking(db, intervals, pattern, sort, top):
    known = sum(i["delta"] is not None for i in intervals)
    db.create_function("matches", 1, lambda name: fnmatch.fnmatchcase(name, pattern))
    matched = db.execute("SELECT count(*) FROM packages WHERE matches(element)").fetchone()[0]
    if min(matched, top if top is not None else matched) * len(intervals) > MAX_CELLS:
        raise ValueError("Too many package intervals to display. Use --top or --pattern")
    rows = []
    for package in db.execute(
        f"""
        SELECT element,present,peak AS peak_exclusive_bytes,
          (SELECT count(*) FROM history h WHERE h.element=p.element) AS distinct_keys,
          (SELECT coalesce(sum(added_bytes),0) FROM deltas d WHERE d.element=p.element) AS incoming_bytes
        FROM packages p WHERE matches(element) ORDER BY {SORT[sort]} DESC, element LIMIT ?
    """,
        (min(top, matched) if top is not None else -1,),
    ):
        row = dict(package)
        if not known:
            row["incoming_bytes"] = None
        changes = {}
        for record in db.execute("SELECT * FROM deltas WHERE element=?", (row["element"],)):
            change = dict(record)
            del change["element"]
            changes[change.pop("seq")] = change
        # A package absent at both ends has no facts, hence a known zero delta.
        row["deltas"] = [
            None if i["delta"] is None else changes.get(i["to_sequence"], dict.fromkeys(i["delta"], 0))
            for i in intervals
        ]
        rows.append(row)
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
    pair["growth"] = []
    pair["lost"] = []
    pair["arrived"] = []
    pair["observed"] = set()
    for package, added, lost in db.execute(
        "SELECT element,added_bytes,lost_bytes FROM deltas WHERE seq=? AND element<>'' AND added_bytes>lost_bytes",
        (after,),
    ):
        pair["growth"].append({"package": package, "added_bytes": added, "lost_bytes": lost})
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


def pressure_evidence(paths, requested):
    """Replay for offline audit without applying ranking or display filters."""
    return _replay(paths, requested=requested)


def turnover(paths, *, pattern="*", sort="incoming", top=20):
    return _replay(paths, pattern=pattern, sort=sort, top=top)


def _replay(paths, *, pattern=None, sort=None, top=None, requested=None):
    if not 2 <= len(paths) <= MAX_CAPTURES:
        raise ValueError(f"Supply between 2 and {MAX_CAPTURES} ordered observations")
    budget = Budget(MAX_INPUT)
    captures, intervals = [], []
    ids = set()
    segment = 0
    remaining = 100_000
    try:
        with closing(sqlite3.connect("")) as db:
            db.row_factory = sqlite3.Row
            db.executescript(_SCHEMA)
            for number, path in enumerate(paths):
                slot = number % 2
                db.execute("DELETE FROM facts WHERE slot=?", (slot,))
                current = observation.load(db, path, budget)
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
                        "INSERT OR IGNORE INTO facts SELECT ?,element,'unkeyed','',0 FROM refs WHERE key IS NULL",
                        (slot,),
                    )
                _snapshot(db, slot, current["unique_bytes"])
                if number:
                    pair = _interval(db, captures[-1], current, slot, segment)
                    if requested is not None:
                        remaining = _evidence(db, pair, slot, requested, remaining)
                    intervals.append(pair)
                    if pair["missing"]:
                        segment += 1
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
                return {**identity, "observations": captures, "intervals": intervals}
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

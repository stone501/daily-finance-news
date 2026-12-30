"""python watch.py poll | test | compare reviewed.json
poll stores local Apple CN snapshots in watch.sqlite3. Keep it on persistent storage.
compare accepts a JSON list of reviewed recommendations from the same window.
Fields: source (gpt/system), company (normalized full legal name), optional id
(unified credit code), private_direct, active_need, reachable, reviewed (booleans),
evidence (URL), score (0-100 under the SAME rubric). Exclude non-sales intelligence.
"""
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import urlopen

APPS = {1476126365: "云账户", 1564728099: "好活"}


def record(db, app, version, released, notes, seen):
    db.execute("""CREATE TABLE IF NOT EXISTS releases
        (app INTEGER, version TEXT, released TEXT, notes TEXT, seen TEXT,
         PRIMARY KEY(app, version))""")
    old = db.execute("SELECT max(released) FROM releases WHERE app=?", (app,)).fetchone()[0]
    cur = db.execute("INSERT OR IGNORE INTO releases VALUES (?,?,?,?,?)",
                     (app, version, released, notes, seen))
    db.commit()
    if not cur.rowcount:
        return "unchanged"
    if old is None:
        return "baseline"
    return "update" if released > old else "backfill"


def poll(db):
    errors = 0
    for app, name in APPS.items():
        try:
            with urlopen(f"https://itunes.apple.com/lookup?id={app}&country=cn", timeout=12) as f:
                item = json.load(f)["results"][0]
            if item["trackId"] != app or not item["version"]:
                raise ValueError("unexpected app")
            released = datetime.fromisoformat(item["currentVersionReleaseDate"].replace("Z", "+00:00"))
            now = datetime.now(timezone.utc)
            if released > now:
                raise ValueError("future timestamp")
            version = item["version"]
            notes = item.get("releaseNotes", "")
            state = record(db, app, version, released.astimezone(timezone.utc).isoformat(),
                           notes, now.isoformat())
            print(json.dumps(dict(app=name, status=state, version=version,
                                  seen=now.isoformat(), published=released.isoformat(),
                                  delay_hours=round((now-released).total_seconds()/3600, 2)
                                  if state == "update" else None,
                                  notes=notes if state == "update" else "",
                                  url=f"https://apps.apple.com/cn/app/id{app}"), ensure_ascii=False))
        except (OSError, ValueError, IndexError, KeyError, TypeError) as exc:
            errors += 1
            print(name, "coverage_error", str(exc), file=sys.stderr)
    return int(errors > 0)


def compare(rows):
    codes = {}
    for r in rows:
        name = "".join(r["company"].split())
        if not name or r["source"] not in ("gpt", "system"):
            raise ValueError("invalid company or source")
        if r.get("id"):
            if codes.setdefault(name, r["id"]) != r["id"]:
                raise ValueError("conflicting company ids")
    result, good = {}, {}
    for src in ("gpt", "system"):
        seen, qualified = set(), set()
        for r in rows:
            if r["source"] != src:
                continue
            name = "".join(r["company"].split())
            key = codes.get(name, name)
            seen.add(key)
            if (all(r.get(k) is True for k in ("private_direct", "active_need", "reachable", "reviewed"))
                    and 80 <= r.get("score", 0) <= 100
                    and r.get("evidence", "").startswith(("https://", "http://"))):
                qualified.add(key)
        good[src] = qualified
        result[src] = dict(total=len(seen), qualified=len(qualified),
                           rate=len(qualified)/len(seen) if seen else None)
    result["system_only"] = sorted(good["system"] - good["gpt"])
    result["missed_by_system"] = sorted(good["gpt"] - good["system"])
    return result


def test():
    db = sqlite3.connect(":memory:")
    for v, d, state in [("1","05","baseline"), ("1","05","unchanged"),
                        ("3","25","update"), ("2","17","backfill")]:
        assert record(db, 1, v, d, "", "30") == state
    a = dict(company="A", source="system", private_direct=True, active_need=True,
             reachable=True, reviewed=True, evidence="https://example.org", score=80)
    b = dict(a, source="gpt", id="X")
    r = compare([a, a, b, dict(a, company="B"), dict(a, company="C", reachable=False),
                 dict(b, company="D", id="Y"), dict(b, company="E", id="Z", score=79)])
    assert r["system_only"] == ["B"] and r["missed_by_system"] == ["Y"]
    assert r["system"]["total"] == 3 and r["gpt"]["qualified"] == 2
    assert compare([])["system"]["rate"] is None
    print("OK")


if __name__ == "__main__":
    if sys.argv[1:] == ["test"]:
        test()
    elif sys.argv[1:] == ["poll"]:
        sys.exit(poll(sqlite3.connect("watch.sqlite3")))
    elif len(sys.argv) == 3 and sys.argv[1] == "compare":
        print(json.dumps(compare(json.loads(Path(sys.argv[2]).read_text(encoding="utf-8-sig"))),
                         ensure_ascii=False, indent=2))
    else:
        sys.exit(__doc__)

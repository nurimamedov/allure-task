"""Local review journal for immutable forecasts, observations and changed judgments."""

import argparse
import datetime as dt
import json
import os
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "assurance"))
from decisions import assess, preflight, next_check, editorial
from catalog import encode, utc


def now():
    return utc(dt.datetime.now(dt.timezone.utc).isoformat())


def review(db, key, phase, data):
    db.executescript("""
      CREATE TABLE IF NOT EXISTS forecast(key TEXT PRIMARY KEY,at TEXT,plan TEXT,sha TEXT,p REAL);
      CREATE TABLE IF NOT EXISTS observation(key TEXT PRIMARY KEY,at TEXT,observed TEXT,assessment TEXT);
      CREATE TABLE IF NOT EXISTS revision_log(key TEXT,at TEXT,reason TEXT,evidence TEXT,judgment TEXT,PRIMARY KEY(key,at));
    """)
    with db:
        if phase == "forecast":
            plan = data["plan"]
            probability = data["probability"]
            if type(probability) not in (int, float) or not 0 <= probability <= 1 or set(data) != {"plan", "probability"}:
                raise ValueError("need a plan and probability")
            checked = preflight(plan)
            if not checked["ready"]:
                raise ValueError("invalid forecast: " + ", ".join(checked["problems"]))
            sha = checked["frozen"]
            db.execute("INSERT INTO forecast VALUES(?,?,?,?,?)", (key, now(), encode(plan), sha, probability))
            return dict(frozen=sha, next_check=next_check(plan))
        row = db.execute("SELECT plan,sha,p FROM forecast WHERE key=?", (key,)).fetchone()
        if not row:
            raise ValueError("forecast required")
        if phase == "observe":
            if set(data) != {"before", "after", "rows"}:
                raise ValueError("observations cannot replace plan")
            packet = dict(data, plan=json.loads(row[0]), frozen=row[1])
            result = assess(packet)
            db.execute("INSERT INTO observation VALUES(?,?,?,?)", (key, now(), encode(data), encode(result)))
            return result
        prev = db.execute("SELECT assessment FROM observation WHERE key=?", (key,)).fetchone()
        if not prev or not all(
            isinstance(data.get(k), str) and data[k].strip() for k in ("reason", "evidence", "judgment")
        ):
            raise ValueError("observation and explanation required")
        db.execute(
            "INSERT INTO revision_log VALUES(?,?,?,?,?)",
            (key, now(), data["reason"], data["evidence"], data["judgment"]),
        )
        return dict(original=json.loads(prev[0]), revised=data)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("forecast", "observe", "revise", "check", "editorial"))
    parser.add_argument("file", type=Path)
    parser.add_argument("--database")
    parser.add_argument("--key")
    args = parser.parse_args()
    data = json.loads(args.file.read_text())
    if args.phase == "check":
        result = assess(data)
    elif args.phase == "editorial":
        result = {"preserved": editorial(data["before"], data["after"])}
    else:
        if not args.database or not args.key:
            parser.error("--database and --key required")
        result = review(sqlite3.connect(args.database), args.key, args.phase, data)
    print(encode(dict(result, phase=args.phase, external_authority=False)))
    return int(result.get("outcome", "pass") != "pass" or result.get("preserved") is False or result.get("ready") is False)


if __name__ == "__main__":
    sys.exit(main())

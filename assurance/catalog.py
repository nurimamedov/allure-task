"""Local, incremental evidence catalogue. All snapshot times in UTC."""

import datetime as dt
import hashlib
import json
import sqlite3


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


def utc(value):
    stamp = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        raise ValueError("timezone required")
    return stamp.astimezone(dt.timezone.utc).isoformat(timespec="microseconds")


class Catalog:
    def __init__(self, path):
        self.db = sqlite3.connect(path, timeout=60)
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS revision(
          name TEXT, rev TEXT, published TEXT, fingerprint TEXT, locator TEXT,
          origin TEXT, meta TEXT, PRIMARY KEY(name,rev));
        CREATE INDEX IF NOT EXISTS by_date ON revision(name,published);
        CREATE TABLE IF NOT EXISTS head(name TEXT PRIMARY KEY, rev TEXT, fingerprint TEXT);
        CREATE TABLE IF NOT EXISTS dependency(decision TEXT, name TEXT, fingerprint TEXT,
          PRIMARY KEY(decision,name));
        CREATE TABLE IF NOT EXISTS scan(unit TEXT PRIMARY KEY, fingerprint TEXT);
        CREATE TABLE IF NOT EXISTS member(unit TEXT, name TEXT, PRIMARY KEY(unit,name));
        """)

    def put(self, name, rev, value, *, published=None, locator="", origin=None, meta=None, current=True):
        if not name or not str(rev).strip() or rev is None:
            raise ValueError("missing identity")
        when = utc(published) if published else None
        data = (name, str(rev), when, digest(value), locator, origin or name, encode(meta or {}))
        old = self.db.execute("SELECT * FROM revision WHERE name=? AND rev=?", data[:2]).fetchone()
        if old and old != data:
            raise ValueError("inconsistent revision " + name + "@" + str(rev))
        if not old:
            self.db.execute("INSERT INTO revision VALUES(?,?,?,?,?,?,?)", data)
        if current:
            self.db.execute("INSERT OR REPLACE INTO head VALUES(?,?,?)", (name, str(rev), digest(data)))
        return data[3]

    def at(self, name, cutoff):
        # Unknown publication times never enter a historical replay.
        rows = self.db.execute(
            "SELECT rev,published,fingerprint,locator,origin,meta FROM revision "
            "WHERE name=? AND published<=? ORDER BY published DESC,rev DESC LIMIT 2",
            (name, utc(cutoff)),
        ).fetchall()
        if not rows or len(rows) > 1 and rows[0][1] == rows[1][1]:
            raise ValueError("unknown or tied revision " + name)
        rev, when, sha, loc, origin, meta = rows[0]
        return dict(name=name, rev=rev, when=when, sha=sha, locator=loc, origin=origin, meta=json.loads(meta))

    def confirm(self, decision, names):
        names = sorted(set(names))
        if not names:
            raise ValueError("empty evidence")
        rows = []
        for name in names:
            row = self.db.execute("SELECT fingerprint FROM head WHERE name=?", (name,)).fetchone()
            if not row:
                raise ValueError("unavailable " + name)
            rows.append((decision, name, row[0]))
        with self.db:
            self.db.execute("DELETE FROM dependency WHERE decision=?", (decision,))
            self.db.executemany("INSERT INTO dependency VALUES(?,?,?)", rows)
        return digest(rows)

    def invalid(self):
        return list(
            self.db.execute(
                "SELECT d.decision,d.name FROM dependency d LEFT JOIN head h "
                "ON d.name=h.name WHERE h.fingerprint IS NOT d.fingerprint ORDER BY 1,2"
            )
        )

    def refresh(self, unit, signature, loader):
        if self.db.execute("SELECT fingerprint FROM scan WHERE unit=?", (unit,)).fetchone() == (signature,):
            return False
        self.remove(unit)
        with self.db:
            names = set(loader())
            if not names:
                raise ValueError("empty unit " + unit)
            self.db.executemany("INSERT INTO member VALUES(?,?)", [(unit, n) for n in sorted(names)])
            self.db.execute("INSERT INTO scan VALUES(?,?)", (unit, signature))
        return True

    def remove(self, unit):
        # Once a change is seen, a failed import must leave the old proof invalid.
        with self.db:
            self.db.execute("DELETE FROM head WHERE name IN (SELECT name FROM member WHERE unit=?)", (unit,))
            self.db.execute("DELETE FROM member WHERE unit=?", (unit,))
            self.db.execute("DELETE FROM scan WHERE unit=?", (unit,))

    def reconcile(self, prefix, units):
        for (unit,) in self.db.execute("SELECT unit FROM scan WHERE unit LIKE ?", (prefix + "%",)).fetchall():
            if unit not in units:
                self.remove(unit)

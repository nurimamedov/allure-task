#!/usr/bin/env python3
"""Version marker of an Allure card: its newest edit-log entry. Read-only (token exchange, then GET).

usage: card_version.py CASE_ID [KNOWN_CHANGE_ID]

Prints JSON: change_id, date, user, action and the changed fields (scenario = steps). With
KNOWN_CHANGE_ID it also lists the edits made after that one and exits 1 when there are any.
lastModifiedDate of a card does not move on step-only edits, so it is not a version marker.
Fallback for sessions without the allure-testops MCP tool get_test_case_changes.
Exit 2 on errors. Settings: ALLURE_TESTOPS_URL, ALLURE_TOKEN and optional ALLURE_API_PREFIX
(default /api/rs) from the environment, or KEY=VALUE lines in the file named by ALLURE_ENV_FILE.
"""
import json
import os
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

LOOKBACK = 50  # edits read when a known marker is compared


def env() -> dict:
    out = {}
    file = os.environ.get("ALLURE_ENV_FILE")
    for line in (Path(file).expanduser().read_text().splitlines() if file else []):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            out[k.removeprefix("export ").strip()] = v.strip().strip('"').strip("'")
    out.update({k: v for k, v in os.environ.items() if k.startswith("ALLURE_")})
    return out


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # never forward the token to another address


def call(url: str, token: str = "", form: dict | None = None) -> dict:
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    data = urllib.parse.urlencode(form).encode() if form else None
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.build_opener(NoRedirect).open(req, timeout=30) as r:
        return json.load(r)


def summarize(row: dict) -> dict:
    fields = []
    for item in row.get("data") or []:
        keys = list((item.get("diff") or {}).keys()) or ([item["type"]] if item.get("type") else [])
        fields += [k for k in keys if k not in fields]
    stamp = row.get("timestamp")
    return {
        "change_id": row.get("id"),
        "date": datetime.fromtimestamp(stamp / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if stamp else None,
        "user": row.get("username"),
        "action": row.get("actionType"),
        "fields": fields,
    }


def version(rows: list, case_id: int, known: int | None = None) -> dict:
    """rows: edit log, newest first. known: the marker saved with the scenario."""
    changes = [summarize(r) for r in rows]
    out = {"case_id": case_id, **(changes[0] if changes else summarize({}))}
    if known is not None:
        ids = [c["change_id"] for c in changes]
        newer = changes[: ids.index(known)] if known in ids else changes
        out["known_change_id"] = known
        out["changed"] = bool(newer)
        out["scenario_changed"] = any("scenario" in c["fields"] for c in newer)
        out["newer"] = newer
        if known not in ids and changes:
            out["warnings"] = [f"marker {known} is not among the last {len(changes)} edits: reread the card in full"]
            out["scenario_changed"] = True
    return out


def fetch(case_id: int, size: int) -> list:
    cfg = env()
    base = cfg["ALLURE_TESTOPS_URL"].rstrip("/")
    token = call(base + "/api/uaa/oauth/token", form={"grant_type": "apitoken", "scope": "openid", "token": cfg["ALLURE_TOKEN"]})["access_token"]
    query = urllib.parse.urlencode({"testCaseId": case_id, "size": size, "sort": "timestamp,desc"})
    page = call(f"{base}{cfg.get('ALLURE_API_PREFIX', '/api/rs')}/testcase/audit?{query}", token)
    return page if isinstance(page, list) else page.get("content") or []


def main(argv: list) -> int:
    if len(argv) not in (1, 2) or not all(a.isdigit() for a in argv):
        print(__doc__.strip().splitlines()[2], file=sys.stderr)
        return 2
    case_id, known = int(argv[0]), int(argv[1]) if len(argv) == 2 else None
    try:
        rows = fetch(case_id, 1 if known is None else LOOKBACK)
    except Exception as error:  # the message may carry the URL with the token exchange, so only the type is shown
        print(f"card_version: {type(error).__name__}", file=sys.stderr)
        return 2
    out = version(rows, case_id, known)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 1 if out.get("changed") else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

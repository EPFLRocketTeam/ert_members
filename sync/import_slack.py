"""Import the people of the ERT Slack workspace into the registry (Members table).

Run inside the sync container:

    python import_slack.py            # dry run: shows what would change, writes nothing
    python import_slack.py --apply    # writes to Grist

Needs SLACK_BOT_TOKEN (the "ERT Members" Slack app, bot scopes users:read + users:read.email)
and the usual GRIST_URL / GRIST_API_KEY / GRIST_DOC_ID of the sync service.

Rules
- People are matched by email (lowercase). Safe to run again: nobody is added twice.
- A new person gets Status "Unknown". Slack can't tell members from alumni, so the leads mark
  their people Active (and everyone else Alumni) afterwards. Only Active people get access.
- An existing person is never overwritten: only empty fields (Slack id, names) are filled in,
  and their Status is left alone.
- Skipped: bots and apps, Slackbot, accounts without an email, and deactivated accounts
  (unless --include-deactivated, which imports them as "Inactive").
- Slack guests (single/multi-channel) are imported with a note, so someone can decide.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

import requests

SLACK_API = os.environ.get("SLACK_API_URL", "https://slack.com/api")


def slack_users(token: str) -> list[dict]:
    """Every user of the workspace (users.list, all pages)."""
    users, cursor = [], ""
    s = requests.Session()
    s.headers["Authorization"] = f"Bearer {token}"
    while True:
        r = s.get(f"{SLACK_API}/users.list", params={"limit": 200, "cursor": cursor}, timeout=30)
        if r.status_code == 429:  # rate limited: Slack says how long to wait
            time.sleep(int(r.headers.get("Retry-After", "5")))
            continue
        r.raise_for_status()
        data = r.json()
        if not data.get("ok"):
            hint = {"missing_scope": "add bot scopes users:read and users:read.email, then reinstall the app",
                    "invalid_auth": "SLACK_BOT_TOKEN is wrong (it starts with xoxb-)",
                    "not_authed": "SLACK_BOT_TOKEN is empty"}.get(data.get("error"), "")
            sys.exit(f"Slack API error: {data.get('error')} {('— ' + hint) if hint else ''}")
        users += data.get("members", [])
        cursor = (data.get("response_metadata") or {}).get("next_cursor") or ""
        if not cursor:
            return users


def split_name(profile: dict) -> tuple[str, str]:
    first = (profile.get("first_name") or "").strip()
    last = (profile.get("last_name") or "").strip()
    if first or last:
        return first, last
    full = (profile.get("real_name") or profile.get("display_name") or "").strip()
    if not full:
        return "", ""
    parts = full.split()
    return parts[0], " ".join(parts[1:])


def classify(users: list[dict], include_deactivated: bool) -> tuple[list[dict], dict]:
    """Slack users -> candidate Members rows, plus counts of what was skipped and why."""
    people, skipped, seen = [], {"bots": 0, "no email": 0, "deactivated": 0, "duplicate email": 0}, set()
    for u in users:
        if u.get("is_bot") or u.get("is_app_user") or u.get("id") == "USLACKBOT":
            skipped["bots"] += 1
            continue
        profile = u.get("profile") or {}
        email = (profile.get("email") or "").strip().lower()
        if not email:
            skipped["no email"] += 1
            continue
        if u.get("deleted") and not include_deactivated:
            skipped["deactivated"] += 1
            continue
        if email in seen:
            skipped["duplicate email"] += 1
            continue
        seen.add(email)
        first, last = split_name(profile)
        note = ""
        if u.get("is_ultra_restricted"):
            note = "Slack single-channel guest"
        elif u.get("is_restricted"):
            note = "Slack guest"
        people.append({"email": email, "first": first, "last": last, "slack_id": u.get("id", ""),
                       "status": "Inactive" if u.get("deleted") else "Unknown", "note": note})
    return people, skipped


def plan(people: list[dict], existing: list[dict]) -> tuple[list[dict], list[dict]]:
    """-> (rows to add, updates {id, fields}) against the current Members records."""
    by_email = {}
    for r in existing:
        e = (r["fields"].get("Email") or "").strip().lower()
        if e:
            by_email.setdefault(e, r)
    adds, updates = [], []
    stamp = time.strftime("%Y-%m-%d")
    for p in people:
        r = by_email.get(p["email"])
        if r is None:
            note = f"Imported from Slack {stamp}" + (f" ({p['note']})" if p["note"] else "")
            adds.append({"First_name": p["first"], "Last_name": p["last"], "Email": p["email"],
                         "Slack_id": p["slack_id"], "Status": p["status"], "Notes": note})
            continue
        f, fields = r["fields"], {}
        if not f.get("Slack_id") and p["slack_id"]:
            fields["Slack_id"] = p["slack_id"]
        if not (f.get("First_name") or "").strip() and p["first"]:
            fields["First_name"] = p["first"]
        if not (f.get("Last_name") or "").strip() and p["last"]:
            fields["Last_name"] = p["last"]
        if fields:
            updates.append({"id": r["id"], "fields": fields})
    return adds, updates


class Grist:
    def __init__(self, url, key, doc):
        self.base, self.doc = url.rstrip("/"), doc
        self.s = requests.Session()
        self.s.headers["Authorization"] = f"Bearer {key}"

    def _req(self, method, path, **kw):
        r = self.s.request(method, f"{self.base}/api/docs/{self.doc}{path}", timeout=60, **kw)
        if r.status_code >= 400:
            sys.exit(f"Grist {method} {path} -> {r.status_code} {r.text[:300]}")
        return r.json() if r.text else None

    def columns(self, table):
        return {c["id"]: c for c in self._req("GET", f"/tables/{table}/columns")["columns"]}

    def ensure_schema(self, apply: bool) -> list[str]:
        """Older registries: add Members.Slack_id and the 'Unknown' status if they're missing."""
        cols, changes = self.columns("Members"), []
        if "Slack_id" not in cols:
            changes.append("add column Members.Slack_id")
            if apply:
                self._req("POST", "/apply", json=[["AddColumn", "Members", "Slack_id", {"type": "Text"}]])
        opts = json.loads(cols.get("Status", {}).get("fields", {}).get("widgetOptions") or "{}")
        choices = opts.get("choices") or []
        if "Unknown" not in choices:
            changes.append("add 'Unknown' to Members.Status choices")
            if apply:
                opts["choices"] = choices + ["Unknown"]
                self._req("PATCH", "/tables/Members/columns",
                          json={"columns": [{"id": "Status", "fields": {"widgetOptions": json.dumps(opts)}}]})
        return changes

    def members(self):
        return self._req("GET", "/tables/Members/records")["records"]

    def add(self, rows):
        for i in range(0, len(rows), 200):
            self._req("POST", "/tables/Members/records", json={"records": [{"fields": f} for f in rows[i:i + 200]]})

    def update(self, ups):
        for i in range(0, len(ups), 200):
            self._req("PATCH", "/tables/Members/records", json={"records": ups[i:i + 200]})

    def log(self, details):
        self._req("POST", "/tables/Sync_log/records", json={"records": [{"fields": {
            "Time": time.time(), "Service": "Slack", "Action": "import people", "Target": "Members",
            "Result": "done", "Details": details}}]})


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--apply", action="store_true", help="write to Grist (default: dry run)")
    p.add_argument("--include-deactivated", action="store_true", help="also import deactivated Slack accounts as Inactive")
    p.add_argument("--show", type=int, default=15, help="how many new people to list in the output")
    a = p.parse_args()

    token = os.environ.get("SLACK_BOT_TOKEN", "")
    need = [n for n in ("SLACK_BOT_TOKEN", "GRIST_API_KEY", "GRIST_DOC_ID") if not os.environ.get(n)]
    if need:
        sys.exit("Missing environment: " + ", ".join(need))

    grist = Grist(os.environ.get("GRIST_URL", "http://grist:8484"), os.environ["GRIST_API_KEY"], os.environ["GRIST_DOC_ID"])
    users = slack_users(token)
    people, skipped = classify(users, a.include_deactivated)
    schema = grist.ensure_schema(a.apply)
    adds, updates = plan(people, grist.members())

    print(f"Slack accounts: {len(users)}  ->  people: {len(people)}  "
          f"(skipped: {', '.join(f'{k} {v}' for k, v in skipped.items() if v) or 'none'})")
    for c in schema:
        print(f"schema: {c}")
    print(f"new people: {len(adds)}  (Status: {sum(r['Status'] == 'Unknown' for r in adds)} Unknown, "
          f"{sum(r['Status'] == 'Inactive' for r in adds)} Inactive)")
    for r in adds[:a.show]:
        print(f"  + {r['First_name']} {r['Last_name']} <{r['Email']}> {r['Notes'].split('(')[-1].rstrip(')') if '(' in r['Notes'] else ''}")
    if len(adds) > a.show:
        print(f"  … and {len(adds) - a.show} more")
    print(f"existing people completed (empty fields only): {len(updates)}")

    if not a.apply:
        print("\nDry run: nothing written. Run again with --apply to import.")
        return
    grist.add(adds)
    grist.update(updates)
    grist.log(f"{len(adds)} added, {len(updates)} completed, from {len(users)} Slack accounts")
    print("\nImported. Next: leads set their people to Active (others to Alumni).")


if __name__ == "__main__":
    main()

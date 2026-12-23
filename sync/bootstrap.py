"""One-time setup of the registry document in a fresh Grist.

Run inside the sync container (it reaches Grist on the internal network):

    docker compose exec sync python bootstrap.py --admin-key <your Grist API key>
    # add --demo to fill in fictional test people (never in production)

It creates the "ERT Members Registry" document in the "ert" team site with
- tables Units / Members / Memberships / Sync_log and their formulas,
- the hierarchy access rules (tested in the prototype),
- readable pages,
- the sync-bot user (document owner) and its API key.
Then it prints the two values to put into Dokploy: REGISTRY_DOC_ID, SYNC_GRIST_API_KEY.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

import requests

p = argparse.ArgumentParser()
p.add_argument("--grist-url", default=os.environ.get("GRIST_URL", "http://grist:8484"))
p.add_argument("--admin-key", required=True, help="API key of the Grist admin (Profile settings -> API key)")
p.add_argument("--doc-name", default="ERT Members Registry")
p.add_argument("--sync-bot", default=os.environ.get("SYNC_BOT_EMAIL", "sync-bot@epflrocketteam.ch"))
p.add_argument("--demo", action="store_true", help="add fictional test people (testing only)")
p.add_argument("--demo-domain", default="@ert.test")
args = p.parse_args()
BASE = args.grist_url.rstrip("/")
H = {"Authorization": f"Bearer {args.admin_key}"}


def api(method, path, headers=None, **kw):
    r = requests.request(method, BASE + path, headers=headers or H, timeout=60, **kw)
    if r.status_code >= 400:
        sys.exit(f"{method} {path} -> {r.status_code} {r.text[:500]}")
    return r.json() if r.text else None


def col(cid, typ, formula=None, **extra):
    c = {"id": cid, "type": typ}
    if formula is not None:
        c.update(isFormula=True, formula=formula)
    if extra:
        c["widgetOptions"] = json.dumps(extra)
    return c


# ---------------------------------------------------------------- document
ws = api("GET", "/api/orgs/current/workspaces")[0]["id"]
existing = [d for w in api("GET", "/api/orgs/current/workspaces") for d in w["docs"] if d["name"] == args.doc_name]
if existing:
    sys.exit(f"A document called '{args.doc_name}' already exists ({existing[0]['id']}). "
             f"Use --doc-name to create another one.")
doc = api("POST", f"/api/workspaces/{ws}/docs", json={"name": args.doc_name})
apply = lambda actions: api("POST", f"/api/docs/{doc}/apply", json=actions)
print("document:", doc)

# ---------------------------------------------------------------- tables
apply([
    ["AddTable", "Units", [
        col("Name", "Text"),
        col("Type", "Choice", choices=["Board", "Pole", "Project", "Team"]),
        col("Parent", "Ref:Units"),
        col("Slack_channel", "Text"),
        col("GitHub_team", "Text"),
        col("Google_group", "Text"),
    ]],
    ["AddTable", "Members", [
        col("First_name", "Text"),
        col("Last_name", "Text"),
        col("Email", "Text"),
        col("Status", "Choice", choices=["Active", "Alumni", "Inactive", "Unknown"]),
        col("GitHub", "Text"),
        col("Slack_id", "Text"),
        col("Google_email", "Text"),
        col("Phone", "Text"),
        col("Joined", "Text"),
        col("Notes", "Text"),
    ]],
    ["AddTable", "Memberships", [
        col("Member", "Ref:Members"),
        col("Unit", "Ref:Units"),
        col("Role", "Choice", choices=["Member", "Lead"]),
        col("Year", "Text"),
        col("Active", "Bool"),
    ]],
    ["AddTable", "Sync_log", [
        col("Time", "DateTime:Europe/Zurich"),
        col("Service", "Choice", choices=["GitHub", "Google", "Slack", "Wiki"]),
        col("Action", "Text"),
        col("Target", "Text"),
        col("Result", "Choice", choices=["planned", "done", "failed", "held", "warning"]),
        col("Details", "Text"),
    ]],
    ["RemoveTable", "Table1"],
])

FORMULAS = {
    "Units": [
        col("Ancestors", "RefList:Units",
            "out, u, seen = [], $Parent, set()\n"
            "while u and u.id not in seen:\n"
            "  seen.add(u.id)\n  out.append(u.id)\n  u = u.Parent\n"
            "return out"),
        col("Path", "Text", "' › '.join([u.Name for u in reversed(list($Ancestors))] + [$Name])"),
        col("Leads", "RefList:Members",
            "return [m.Member.id for m in Memberships.lookupRecords(Unit=$id, Role='Lead', Active=True)\n"
            "        if m.Member.Status == 'Active']"),
        # lists (not text!): access rules use `in`, which on text would match substrings
        col("Lead_emails", "Any", "sorted({m.Email.strip().lower() for m in $Leads if m.Email})"),
        col("Above_emails", "Any",
            "s = set()\nfor a in $Ancestors:\n  s.update(a.Lead_emails or [])\nreturn sorted(s)"),
        col("Manager_emails", "Any", "sorted(set($Lead_emails or []) | set($Above_emails or []))"),
        col("Active_members", "Numeric",
            "len([m for m in Memberships.lookupRecords(Unit=$id, Active=True) if m.Member.Status == 'Active'])"),
    ],
    "Memberships": [
        col("Manager_emails", "Any",
            "return ($Unit.Manager_emails if $Role == 'Member' else $Unit.Above_emails) or []"),
    ],
    "Members": [
        col("Name", "Text", "($First_name + ' ' + $Last_name).strip()"),
        col("Memberships", "RefList:Memberships", "Memberships.lookupRecords(Member=$id, Active=True)"),
        col("Units", "Text",
            "', '.join(sorted(('%s (%s)' % (m.Unit.Name, m.Role)) if m.Role == 'Lead' else m.Unit.Name\n"
            "                 for m in $Memberships))"),
        col("Is_lead", "Bool", "$Status == 'Active' and any(m.Role == 'Lead' for m in $Memberships)"),
        col("Manager_emails", "Any",
            "s = set()\nfor m in $Memberships:\n  s.update(m.Manager_emails or [])\n"
            "for root in Units.lookupRecords(Parent=0):\n  s.update(root.Lead_emails or [])\n"
            "s.discard(($Email or '').strip().lower())\nreturn sorted(s)"),
    ],
}
apply([["AddColumn", t, c["id"], {k: v for k, v in c.items() if k != "id"}]
       for t, cols in FORMULAS.items() for c in cols])

# ---------------------------------------------------------------- access rules
OWNER, MGR, SELF = "user.Access == OWNER", "user.Email in rec.Manager_emails", "user.Email == rec.Email"
RULES = {
    ("*", "*"): [(OWNER, "all", "IT / board admins (document owners) can do everything"),
                 ("", "-S", "nobody else may change the structure or write formulas")],
    ("Units", "*"): [(OWNER, "+CRUD", ""), ("", "+R-CUD", "the org tree is visible to all, edited only by owners")],
    ("Members", "Phone,Google_email"): [(OWNER, "+RU", ""),
                                        (f"{MGR} or {SELF}", "+RU", "private: the person and the people above them"),
                                        ("", "-RU", "")],
    ("Members", "Notes"): [(OWNER, "+RU", ""), (MGR, "+RU", "managers only"), ("", "-RU", "")],
    ("Members", "Status,Email"): [(OWNER, "+U", ""),
                                  (MGR, "+U", "a person can't change their own status or login email"),
                                  ("", "-U", "")],
    ("Members", "*"): [(OWNER, "+CRUD", ""),
                       ("user.Me.Is_lead", "+C", "any active lead can register a new person"),
                       (MGR, "+RU", "people above you can edit your record"),
                       (SELF, "+RU", "you can edit your own contact details"),
                       ("", "+R-CUD", "directory is visible to everybody")],
    ("Memberships", "*"): [(OWNER, "+CRUD", ""),
                           ("user.Email in newRec.Manager_emails", "+C", "add people only inside your branch"),
                           ("user.Email in rec.Manager_emails and user.Email in newRec.Manager_emails", "+U",
                            "change only inside your branch, before AND after the change"),
                           (MGR, "+D", ""),
                           ("", "+R-CUD", "")],
    ("Sync_log", "*"): [(OWNER, "+CRUD", ""),
                        ("user.Me.Is_lead", "+R-CUD", "leads can see what the sync did"),
                        ("", "-CRUD", "")],
}
acts = [["RemoveRecord", "_grist_ACLRules", 1], ["RemoveRecord", "_grist_ACLResources", 1]]
pos, res = 1, 0
for (t, cols), lst in RULES.items():
    res -= 1
    acts.append(["AddRecord", "_grist_ACLResources", res, {"tableId": t, "colIds": cols}])
    if (t, cols) == ("*", "*"):
        acts.append(["AddRecord", "_grist_ACLRules", None, {
            "resource": res, "aclFormula": "", "permissionsText": "", "rulePos": pos,
            "memo": "user.Me = the person's row in Members (matched by login email)",
            "userAttributes": json.dumps({"name": "Me", "tableId": "Members", "lookupColId": "Email",
                                          "charId": "Email"})}])
        pos += 1
    for formula, perms, memo in lst:
        acts.append(["AddRecord", "_grist_ACLRules", None, {
            "resource": res, "aclFormula": formula, "permissionsText": perms, "rulePos": pos, "memo": memo}])
        pos += 1
apply(acts)


# ---------------------------------------------------------------- layout
def get(table):
    return api("GET", f"/api/docs/{doc}/tables/{table}/records")["records"]


tables = {t["fields"]["tableId"]: t["id"] for t in get("_grist_Tables")}
cols = {(c["fields"]["parentId"], c["fields"]["colId"]): c["id"] for c in get("_grist_Tables_column")}
cref = lambda t, c: cols[(tables[t], c)]
acts = []
for t, c, tt, tc in [("Units", "Parent", "Units", "Name"), ("Units", "Leads", "Members", "Name"),
                     ("Memberships", "Member", "Members", "Name"), ("Memberships", "Unit", "Units", "Path"),
                     ("Members", "Memberships", "Memberships", "Unit")]:
    acts += [["ModifyColumn", t, c, {"visibleCol": cref(tt, tc)}],
             ["SetDisplayFormula", t, None, cref(t, c), f"${c}.{tc}"]]
apply(acts)
LAYOUT = {
    "Members": ["First_name", "Last_name", "Email", "Status", "Units", "Phone", "GitHub", "Google_email",
                "Slack_id", "Joined", "Notes", "Is_lead", "Manager_emails"],
    "Memberships": ["Member", "Unit", "Role", "Year", "Active", "Manager_emails"],
    "Units": ["Name", "Type", "Parent", "Path", "Leads", "Active_members", "Slack_channel", "GitHub_team",
              "Google_group", "Manager_emails"],
    "Sync_log": ["Time", "Service", "Action", "Target", "Result", "Details"],
}
WIDTH = {"Path": 260, "Unit": 260, "Manager_emails": 320, "Units": 220, "Email": 200, "Leads": 180,
         "Google_email": 190, "Details": 360}
sections, fields = get("_grist_Views_section"), get("_grist_Views_section_field")
acts, page_view = [], {}
for t, order in LAYOUT.items():
    for s in sections:
        f = s["fields"]
        if f["tableRef"] != tables[t] or f["parentId"] <= 0 or f["parentKey"] != "record":
            continue
        page_view[t] = f["parentId"]
        old = [x["id"] for x in fields if x["fields"]["parentId"] == s["id"]]
        if old:
            acts.append(["BulkRemoveRecord", "_grist_Views_section_field", old])
        acts += [["AddRecord", "_grist_Views_section_field", None,
                  {"parentId": s["id"], "colRef": cref(t, c), "parentPos": i + 1, "width": WIDTH.get(c, 130)}]
                 for i, c in enumerate(order)]
order = list(LAYOUT)
for pg in get("_grist_Pages"):
    t = [k for k, v in page_view.items() if v == pg["fields"]["viewRef"]]
    if t:
        acts.append(["UpdateRecord", "_grist_Pages", pg["id"], {"pagePos": order.index(t[0]) + 1}])
apply(acts)

# root of the org tree (Pres + VP are added as its leads)
api("POST", f"/api/docs/{doc}/tables/Units/records",
    json={"records": [{"fields": {"Name": "ERT Presidency", "Type": "Board", "Slack_channel": "#board"}}]})

# ---------------------------------------------------------------- sync-bot
# Grist trusts X-Forwarded-Email on the internal network (that's how the Slack login reaches it),
# so we can act as the bot here once to get its API key.
bot_h = {"X-Forwarded-Email": args.sync_bot, "X-Requested-With": "XMLHttpRequest"}
r = requests.get(f"{BASE}/api/profile/apiKey", headers=bot_h, timeout=30)
bot_key = r.text.strip().strip('"') if r.ok and r.text.strip() not in ("", "null") else None
if not bot_key:
    r = requests.post(f"{BASE}/api/profile/apikey", headers=bot_h, timeout=30)
    if not r.ok:
        sys.exit(f"could not create the sync-bot API key: {r.status_code} {r.text[:200]}")
    bot_key = r.text.strip().strip('"')
api("PATCH", f"/api/docs/{doc}/access", json={"delta": {"users": {args.sync_bot: "owners"}}})

# ---------------------------------------------------------------- demo data
if args.demo:
    D = args.demo_domain
    units = [("IT", "Pole", "ERT Presidency", "it"), ("Web", "Team", "IT", "web"),
             ("Competition", "Project", "ERT Presidency", "competition"),
             ("Propulsion", "Team", "Competition", "propulsion"), ("Avionics", "Team", "Competition", "avionics")]
    uid = {r["fields"]["Name"]: r["id"] for r in get("Units")}
    for name, typ, parent, gh in units:
        uid[name] = api("POST", f"/api/docs/{doc}/tables/Units/records", json={"records": [{"fields": {
            "Name": name, "Type": typ, "Parent": uid[parent], "GitHub_team": gh}}]})["records"][0]["id"]
    people = [("Alice", "Martin", "alice.pres", [("ERT Presidency", "Lead")]),
              ("Chloé", "Dubois", "chloe.head-it", [("IT", "Lead")]),
              ("Dario", "Rossi", "dario.tl-web", [("Web", "Lead")]),
              ("Emma", "Weber", "emma.web", [("Web", "Member")]),
              ("Fabian", "Schmid", "fabian.se", [("Competition", "Lead")]),
              ("Giulia", "Bianchi", "giulia.tl-prop", [("Propulsion", "Lead")]),
              ("Noah", "Brunner", "noah.prop", [("Propulsion", "Member")]),
              ("Ian", "Steiner", "ian.se", [("Avionics", "Member")])]
    recs = api("POST", f"/api/docs/{doc}/tables/Members/records", json={"records": [{"fields": {
        "First_name": f, "Last_name": l, "Email": e + D, "Status": "Active",
        "GitHub": e.split(".")[0] + "-gh" if e != "ian.se" else ""}} for f, l, e, _ in people]})["records"]
    ms = [{"fields": {"Member": rec["id"], "Unit": uid[u], "Role": role, "Year": "2026-27", "Active": True}}
          for (f, l, e, roles), rec in zip(people, recs) for u, role in roles]
    api("POST", f"/api/docs/{doc}/tables/Memberships/records", json={"records": ms})
    print("demo data added")

print("\nDone. Put these into Dokploy -> Environment, then redeploy:")
print(f"  REGISTRY_DOC_ID={doc}")
print(f"  SYNC_GRIST_API_KEY={bot_key}")

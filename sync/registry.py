"""Read the member registry from Grist and write to its Sync_log table."""
from __future__ import annotations

import time
from dataclasses import dataclass, field

import requests


@dataclass
class Unit:
    id: int
    name: str
    type: str
    parent: int
    github_team: str = ""
    google_group: str = ""
    slack_channel: str = ""


@dataclass
class Member:
    id: int
    name: str
    email: str
    status: str
    github: str = ""
    google_email: str = ""


@dataclass
class Membership:
    id: int
    member: int
    unit: int
    role: str
    active: bool


@dataclass
class Registry:
    units: dict[int, Unit] = field(default_factory=dict)
    members: dict[int, Member] = field(default_factory=dict)
    memberships: list[Membership] = field(default_factory=list)

    def active_memberships(self):
        """(membership, member, unit) for active memberships of active members."""
        for ms in self.memberships:
            m = self.members.get(ms.member)
            u = self.units.get(ms.unit)
            if ms.active and m and u and m.status == "Active":
                yield ms, m, u


def _s(v) -> str:
    return (v or "").strip() if isinstance(v, str) else ""


class GristClient:
    def __init__(self, url: str, api_key: str, doc_id: str, timeout: float = 30):
        self.base = url.rstrip("/")
        self.doc = doc_id
        self.s = requests.Session()
        self.s.headers["Authorization"] = f"Bearer {api_key}"
        self.timeout = timeout

    def version(self) -> int:
        """Number of the document's latest action: changes whenever anyone edits it."""
        r = self.s.get(f"{self.base}/api/docs/{self.doc}/states", timeout=self.timeout)
        r.raise_for_status()
        states = r.json().get("states") or [{"n": 0}]
        return int(states[0]["n"])

    def _records(self, table: str) -> list[dict]:
        r = self.s.get(f"{self.base}/api/docs/{self.doc}/tables/{table}/records", timeout=self.timeout)
        r.raise_for_status()
        return r.json()["records"]

    def load(self) -> Registry:
        reg = Registry()
        for r in self._records("Units"):
            f = r["fields"]
            reg.units[r["id"]] = Unit(r["id"], _s(f.get("Name")), _s(f.get("Type")), f.get("Parent") or 0,
                                      _s(f.get("GitHub_team")), _s(f.get("Google_group")), _s(f.get("Slack_channel")))
        for r in self._records("Members"):
            f = r["fields"]
            name = f"{_s(f.get('First_name'))} {_s(f.get('Last_name'))}".strip()
            reg.members[r["id"]] = Member(r["id"], name, _s(f.get("Email")).lower(), _s(f.get("Status")),
                                          _s(f.get("GitHub")), _s(f.get("Google_email")).lower())
        for r in self._records("Memberships"):
            f = r["fields"]
            reg.memberships.append(Membership(r["id"], f.get("Member") or 0, f.get("Unit") or 0,
                                              _s(f.get("Role")) or "Member", bool(f.get("Active"))))
        return reg

    def log(self, rows: list[dict]) -> bool:
        """rows: {service, action, target, result, details}. Returns True if something was written."""
        if not rows:
            return False
        now = time.time()
        recs = [{"fields": {"Time": now, "Service": r["service"], "Action": r["action"], "Target": r["target"],
                            "Result": r["result"], "Details": r.get("details", "")}} for r in rows]
        r = self.s.post(f"{self.base}/api/docs/{self.doc}/tables/Sync_log/records", json={"records": recs},
                        timeout=self.timeout)
        r.raise_for_status()
        return True

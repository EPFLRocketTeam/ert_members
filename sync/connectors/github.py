"""GitHub: team membership in the ERT organisation, driven by Units.GitHub_team.

Rules
- A unit with a GitHub_team maps to that team (slug). Its active members are team
  "member"s, its leads are team "maintainer"s.
- Adding someone who isn't in the org yet makes GitHub send them an org invitation.
- Only people known to the registry (their GitHub username is in Members) are ever
  removed from a team. Anybody else in a team (externals, bots) is left alone.
- Teams are never created or deleted here; a missing team is reported.
"""
from __future__ import annotations

import requests

from registry import Registry

SERVICE = "GitHub"


def desired_state(reg: Registry) -> tuple[dict[str, dict[str, str]], list[str]]:
    """team slug -> {github username (lowercase): role}, plus warnings."""
    teams: dict[str, dict[str, str]] = {}
    warnings: list[str] = []
    for ms, m, u in reg.active_memberships():
        if not u.github_team:
            continue
        team = teams.setdefault(u.github_team.lower(), {})
        if not m.github:
            warnings.append(f"{m.name or m.email} is in {u.name} but has no GitHub username")
            continue
        role = "maintainer" if ms.role == "Lead" else "member"
        user = m.github.lower()
        if team.get(user) != "maintainer":
            team[user] = role
    return teams, sorted(set(warnings))


def managed_users(reg: Registry) -> set[str]:
    return {m.github.lower() for m in reg.members.values() if m.github}


def plan(desired: dict[str, dict[str, str]], current: dict[str, dict[str, str]],
         managed: set[str]) -> list[dict]:
    actions = []
    for team, want in sorted(desired.items()):
        have = current.get(team)
        if have is None:
            continue  # missing team, reported by the caller
        for user, role in sorted(want.items()):
            if user not in have:
                actions.append({"service": SERVICE, "op": "add", "team": team, "user": user, "role": role})
            elif have[user] != role:
                actions.append({"service": SERVICE, "op": "set_role", "team": team, "user": user, "role": role})
        for user in sorted(have):
            if user not in want and user in managed:
                actions.append({"service": SERVICE, "op": "remove", "team": team, "user": user})
    return actions


def describe(a: dict) -> tuple[str, str]:
    if a["op"] == "add":
        return f"add as {a['role']}", f"{a['team']} ← {a['user']}"
    if a["op"] == "set_role":
        return f"make {a['role']}", f"{a['team']} · {a['user']}"
    return "remove", f"{a['team']} ✕ {a['user']}"


class GitHub:
    def __init__(self, org: str, token: str, api_url: str = "https://api.github.com", timeout: float = 30):
        self.org = org
        self.api = api_url.rstrip("/")
        self.s = requests.Session()
        self.s.headers.update({"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                               "X-GitHub-Api-Version": "2022-11-28"})
        self.timeout = timeout

    def _paged(self, path: str, params: dict) -> list[dict] | None:
        out, page = [], 1
        while True:
            r = self.s.get(f"{self.api}{path}", params={**params, "per_page": 100, "page": page},
                           timeout=self.timeout)
            if r.status_code == 404:
                return None
            r.raise_for_status()
            batch = r.json()
            out.extend(batch)
            if len(batch) < 100:
                return out
            page += 1

    def current_state(self, teams: list[str]) -> tuple[dict[str, dict[str, str]], list[str]]:
        state, missing = {}, []
        for team in teams:
            path = f"/orgs/{self.org}/teams/{team}/members"
            maint = self._paged(path, {"role": "maintainer"})
            if maint is None:
                missing.append(team)
                continue
            members = self._paged(path, {"role": "member"}) or []
            state[team] = {u["login"].lower(): "member" for u in members}
            state[team].update({u["login"].lower(): "maintainer" for u in maint})
        return state, missing

    def apply(self, a: dict) -> None:
        url = f"{self.api}/orgs/{self.org}/teams/{a['team']}/memberships/{a['user']}"
        if a["op"] in ("add", "set_role"):
            r = self.s.put(url, json={"role": a["role"]}, timeout=self.timeout)
        else:
            r = self.s.delete(url, timeout=self.timeout)
        if r.status_code >= 400:
            raise RuntimeError(f"HTTP {r.status_code}: {r.text[:200]}")

"""ERT sync service: makes GitHub (later Google, Wiki.js, Slack channels) match the registry.

- Checks every CHANGE_POLL_SECONDS whether the registry document changed (one small
  request) and reconciles shortly after a change; also does a full reconcile every
  SYNC_INTERVAL_MINUTES to catch changes made by hand in GitHub & co.
  (Polling instead of Grist webhooks: Grist only allows https webhooks except to
  localhost, and opening it to any URL would let document owners call internal services.)
- DRY_RUN=true (default): only writes the planned actions to the Sync_log table.
- Removals above MAX_REMOVALS_PER_RUN are held back (protects against a broken sheet).

HTTP (internal network only):  GET /healthz  -> status of the last run
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from connectors import github
from registry import GristClient

log = logging.getLogger("sync")


def env_bool(name: str, default: bool) -> bool:
    v = os.environ.get(name)
    return default if v is None or v == "" else v.strip().lower() in ("1", "true", "yes", "on")


class Syncer:
    def __init__(self):
        self.dry_run = env_bool("DRY_RUN", True)
        self.max_removals = int(os.environ.get("MAX_REMOVALS_PER_RUN", "5"))
        self.grist = None
        if os.environ.get("GRIST_API_KEY") and os.environ.get("GRIST_DOC_ID"):
            self.grist = GristClient(os.environ.get("GRIST_URL", "http://grist:8484"),
                                     os.environ["GRIST_API_KEY"], os.environ["GRIST_DOC_ID"])
        self.gh = None
        if os.environ.get("GITHUB_TOKEN"):
            self.gh = github.GitHub(os.environ.get("GITHUB_ORG", "EPFLRocketTeam"), os.environ["GITHUB_TOKEN"],
                                    os.environ.get("GITHUB_API_URL", "https://api.github.com"))
        self.last_logged_plan = None
        self.seen_version = None  # registry version handled by the last run
        self.status = {"last_run": None, "ok": None, "message": "not run yet", "dry_run": self.dry_run}

    def changed(self) -> bool:
        return bool(self.grist) and self.grist.version() != self.seen_version

    def run_once(self, reason: str) -> dict:
        try:
            msg = self._run(reason)
            self.status.update(last_run=time.time(), ok=True, message=msg)
        except Exception as e:  # keep the loop alive, report in /healthz and the container log
            log.exception("sync failed")
            self.status.update(last_run=time.time(), ok=False, message=f"{type(e).__name__}: {e}")
        return self.status

    def _run(self, reason: str) -> str:
        if not self.grist:
            return "waiting for configuration: set GRIST_API_KEY and GRIST_DOC_ID"
        v0 = self.grist.version()
        reg = self.grist.load()
        rows: list[dict] = []
        notes: list[str] = []

        if self.gh:
            desired, warnings = github.desired_state(reg)
            current, missing = self.gh.current_state(sorted(desired))
            warnings += [f"GitHub team '{t}' does not exist in {self.gh.org} (create it or fix GitHub_team)"
                         for t in missing]
            actions = github.plan(desired, current, github.managed_users(reg))
            removals = [a for a in actions if a["op"] == "remove"]
            held = []
            if len(removals) > self.max_removals:
                held = removals
                actions = [a for a in actions if a["op"] != "remove"]
                warnings.append(f"{len(removals)} removals held back (limit {self.max_removals}): check the "
                                f"registry, then raise MAX_REMOVALS_PER_RUN for one run if they are right")

            signature = json.dumps([actions, held, warnings], sort_keys=True)
            fresh = signature != self.last_logged_plan  # don't repeat an identical plan every run
            for a in actions:
                action, target = github.describe(a)
                if self.dry_run:
                    if fresh:
                        rows.append(dict(service="GitHub", action=action, target=target, result="planned"))
                    continue
                try:
                    self.gh.apply(a)
                    rows.append(dict(service="GitHub", action=action, target=target, result="done"))
                except Exception as e:
                    rows.append(dict(service="GitHub", action=action, target=target, result="failed",
                                     details=str(e)[:300]))
            if fresh:
                for a in held:
                    action, target = github.describe(a)
                    rows.append(dict(service="GitHub", action=action, target=target, result="held",
                                     details="too many removals in one run"))
                for w in warnings:
                    rows.append(dict(service="GitHub", action="warning", target="", result="warning", details=w))
            self.last_logged_plan = signature if self.dry_run else None
            notes.append(f"GitHub: {len(actions)} action(s), {len(held)} held, {len(warnings)} warning(s)")
        else:
            notes.append("GitHub: no GITHUB_TOKEN, skipped")

        wrote = self.grist.log(rows)
        # our own Sync_log write bumps the version by one: don't treat it as a registry change
        v1 = self.grist.version()
        self.seen_version = v1 if v1 == v0 + (1 if wrote else 0) else v0
        msg = f"{reason}: " + "; ".join(notes) + (" [dry run]" if self.dry_run else "")
        log.info(msg)
        return msg


class Handler(BaseHTTPRequestHandler):
    syncer: Syncer

    def do_GET(self):
        code, body = (200, self.syncer.status) if self.path == "/healthz" else (404, {"error": "not found"})
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, fmt, *args):
        pass


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    syncer = Syncer()
    Handler.syncer = syncer
    port = int(os.environ.get("PORT", "8080"))
    threading.Thread(target=ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever, daemon=True).start()
    log.info("sync service on :%d, dry_run=%s", port, syncer.dry_run)

    interval = float(os.environ.get("SYNC_INTERVAL_MINUTES", "15")) * 60
    poll = float(os.environ.get("CHANGE_POLL_SECONDS", "60"))
    settle = float(os.environ.get("CHANGE_SETTLE_SECONDS", "15"))
    time.sleep(float(os.environ.get("STARTUP_DELAY_SECONDS", "10")))
    syncer.run_once("startup")
    last_full = time.time()
    while True:
        time.sleep(poll)
        try:
            if syncer.changed():
                time.sleep(settle)  # let a burst of edits finish -> one run
                syncer.run_once("registry changed")
                last_full = time.time()
                continue
        except Exception as e:
            log.warning("change check failed: %s", e)
        if time.time() - last_full >= interval:
            syncer.run_once("scheduled")
            last_full = time.time()


if __name__ == "__main__":
    main()

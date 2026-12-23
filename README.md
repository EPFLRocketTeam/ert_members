# ERT Members

One registry of everybody in the EPFL Rocket Team (members, leads, alumni) and the
service that turns it into access: GitHub teams first, then Google Groups, Wiki.js
groups and Slack channels.

- **Registry**: [Grist](https://github.com/gristlabs/grist-core) (open source, Apache 2.0),
  a spreadsheet with a real database and row-level access rules.
- **Login**: "Sign in with Slack" through [oauth2-proxy](https://oauth2-proxy.github.io/oauth2-proxy/).
  Everybody in ERT, alumni included, has a Slack account.
- **Sync**: a small Python service. It reads the registry and makes GitHub match it.
  It is in **dry run** until you switch it on: it only writes what it *would* do into the
  `Sync_log` table.

```
internet ─HTTPS─► Dokploy/Traefik ─► auth (oauth2-proxy, Slack) ─► grist:8484 ◄── sync (polls, API)
                                         adds X-Forwarded-Email                    └─► GitHub API
```

## Who manages whom

`Units` is the org tree: Presidency → poles (Heads) / Competition (SE) / Space Race (SRB) →
teams (TL). `Memberships` says who is in which unit and whether they lead it. Everybody can
manage everyone below them:

| | can |
|---|---|
| TL | add/remove members of their team, edit their records, see their phones |
| Head / SE / SRB | the same for every team in their branch, appoint TLs |
| Pres / VP | everyone |
| member | edit their own contact details, read the directory |
| document owners (IT) | everything, incl. the org tree and Pres/VP (elected at the AG) |

Nobody can move people outside their branch or give themselves more rights: the rules check
each change before *and* after it. Phones and personal Google addresses are visible only to
the person and the people above them. These rules were tested with 39 automated cases
(TL, SE, Head, President, member, alumni, look-alike emails, CSV export).

## Setup on Dokploy

### 1. Before you start
- **DNS** (Jordan): `members.epfl-rocket-team.ch` → A record to the Dokploy server.
- **GitHub**: this repo pushed to `EPFLRocketTeam/ert_members` (private is fine).
- **Slack app** (any workspace admin, 5 minutes):
  1. <https://api.slack.com/apps> → *Create New App* → *From scratch* → name `ERT Members`,
     workspace ERT.
  2. *OAuth & Permissions* → *Redirect URLs* → add
     `https://members.epfl-rocket-team.ch/oauth2/callback`.
  3. Same page → *User Token Scopes* → add `openid`, `email`, `profile`.
  4. *Basic Information* → copy **Client ID** and **Client Secret**.
  5. Don't enable public distribution: then only members of the ERT workspace can sign in.

### 2. Create the service
1. Dokploy → new project `members` → *Create Service* → **Compose**.
2. Provider: GitHub, repo `EPFLRocketTeam/ert_members`, branch `main`, path `./docker-compose.yml`.
3. *Environment*: paste `.env.example` and fill it in. Secrets:
   `openssl rand -base64 32` (for `OAUTH2_PROXY_COOKIE_SECRET` use
   `openssl rand -base64 32 | tr -- '+/' '-_'`). `GRIST_ADMIN_EMAIL` = your Slack email.
4. *Domains*: host `members.epfl-rocket-team.ch`, **service `auth`, port `4180`**, HTTPS on.
   ⚠️ Never add a domain to `grist` or `sync`. Grist trusts the login header, so it must only
   be reachable through `auth`.
5. *Deploy*.

### 3. First login and the registry document
1. Open <https://members.epfl-rocket-team.ch> → Slack login with the admin account. You are the
   owner of the `ert` team site.
2. Profile (top right) → *Profile settings* → *API* → create an API key.
3. Dokploy → the compose service → *Docker Terminal* on the `sync` container (or SSH:
   `docker exec -it <sync container> sh`), then:
   ```
   python bootstrap.py --admin-key <your API key>
   ```
   It creates the document "ERT Members Registry" (tables, formulas, access rules, pages),
   the `sync-bot` user and prints two values.
4. Put `REGISTRY_DOC_ID` and `SYNC_GRIST_API_KEY` into *Environment* → *Deploy* again.
5. Share the document (*Share* → *Manage users*) with the people who should use it, as
   **Editor**: the access rules decide what each of them can really do.

### 4. Import everybody from Slack
1. Slack app → *OAuth & Permissions* → *Bot Token Scopes*: `users:read`, `users:read.email` →
   *Install to Workspace*. Copy the **Bot User OAuth Token** (`xoxb-…`) into `SLACK_BOT_TOKEN` → *Deploy*.
2. In the `sync` container: `python import_slack.py` (dry run: shows who would be added).
3. If it looks right: `python import_slack.py --apply`.

Everyone is matched by email, so running it again later only adds the new people. New people
get Status **Unknown**: Slack can't tell members from alumni. Leads then add their people to their
team (`Memberships`) and set them **Active**; the rest become **Alumni**. Only Active people get
access anywhere. Bots, Slackbot and deactivated accounts are skipped (`--include-deactivated`
imports the latter as Inactive); Slack guests are imported with a note.

### 5. GitHub sync (dry run first)
1. An org owner creates a fine-grained token: resource owner **EPFLRocketTeam**, permission
   *Organization → Members: Read and write*. Put it in `GITHUB_TOKEN` → *Deploy*.
2. In `Units`, fill `GitHub_team` with the team **slug** (as in the team's URL).
   Teams are never created by the sync; a missing one shows up as a warning.
3. Open `Sync_log`: rows marked `planned` are what would happen. When they look right, set
   `SYNC_DRY_RUN=false` → *Deploy*.

How it decides:
- active members of a unit → team **member**, its leads → team **maintainer**;
- people not yet in the org get the GitHub org invitation automatically;
- it only ever removes people the registry knows (their GitHub username is in `Members`):
  externals and bots in a team are left alone;
- more than `SYNC_MAX_REMOVALS` (default 5) removals in one run are held back and reported.

It reacts within ~1 minute of a registry change and does a full check every 15 minutes.
(It polls Grist instead of using webhooks: Grist allows plain-http webhooks only to
localhost, and opening them to any address would let document owners call internal
services.)

### 6. Backups
`grist-data` holds everything. Set up a Dokploy volume backup to S3 once a destination
exists; until then download the document weekly (*Share* → *Download*, includes history).

## Day to day
- `/admin` on the site: Grist admin panel (as `GRIST_ADMIN_EMAIL`, or with `GRIST_BOOT_KEY`).
- Sync health: `docker exec <sync container> python -c "import urllib.request;print(urllib.request.urlopen('http://localhost:8080/healthz').read().decode())"`
  or the container logs in Dokploy.
- Tests: `cd sync && python -m unittest discover -s tests`.

## Troubleshooting
- **Grist container restarts with sandbox errors**: the image sandboxes formulas with gVisor.
  If the host doesn't allow it, add `GRIST_SANDBOX_FLAVOR: unsandboxed` to the `grist`
  environment (acceptable here: only owners can write formulas).
- **Slack login loops or says "invalid redirect"**: the redirect URL in the Slack app must
  be exactly `https://<MEMBERS_DOMAIN>/oauth2/callback`.
- **Image tag not found**: check the current tags of `gristlabs/grist-oss` on Docker Hub and
  set `GRIST_VERSION`.

## Next steps
1. Fill the real org tree; leads sort the imported people into teams (Active / Alumni).
2. Share the document with active members automatically.
3. Connectors: Google Groups (Workspace for Nonprofits, Admin SDK), Wiki.js groups,
   Slack channels (workspace invites/deactivation stay manual on Slack Free: the sync will
   post the list for admins).

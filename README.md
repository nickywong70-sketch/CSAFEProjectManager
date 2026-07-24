# Telegram Project Tracker Bot

A Telegram bot for a small team to track ongoing projects and tasks.

- **In a private chat (DM)** — create projects, update their status, mark them
  complete, edit details.
- **In your team group** — call `/report` (or `/list`) to see the status of
  every ongoing project at a glance. Mutating commands are blocked in groups.
- **On completion** — each completed project is appended to a log file in a
  **GitHub repository** via a commit, giving you a permanent, browsable history.

Storage is **SQLite** — a local file in development, or a **cloud libSQL
database (Turso)** in production so data survives restarts without a persistent
disk. The service is a **webhook-based FastAPI app** you deploy as a container
(Render / Railway / Fly.io / your own VM). It **registers its own Telegram
webhook on startup**, so deploying is self-contained.

---

## Command reference

| Command | Where | What it does |
|---|---|---|
| `/new` | DM | Guided flow to create a project (name → description → owner → priority → due) |
| `/update` | DM | Guided status update. Quick form: `/update 3 in progress fixed the API` |
| `/complete <number>` | DM | Mark a project done → commits it to the GitHub log |
| `/edit <number> <field> <value>` | DM | Fix a detail (`name`, `description`, `owner`, `priority`, `due`) |
| `/report` | anywhere | Grouped status report of all ongoing projects |
| `/list` | anywhere | Compact list of ongoing projects |
| `/project <number>` | anywhere | Full detail of one project |
| `/cancel` | DM | Abort the current guided flow |
| `/help` | anywhere | Usage help |

**Project numbers are positions**, not fixed IDs: `/list` and `/report` number
the ongoing projects `1, 2, 3…`, and when an earlier project is completed the
rest shift up (what was `#2` becomes `#1`). Commands take the current number, so
check `/list` before acting. The `/project <number>` detail view also shows the
latest update note.

Statuses: **Not Started · In Progress · Blocked · On Hold · Completed**.
Status input is fuzzy — `wip`, `doing`, `done`, `blocked`, `paused`, etc. all map
to a canonical value.

---

## Architecture

```
                    ┌─ on startup: self-registers webhook ─┐
                    ▼                                       │
Telegram  ──webhook POST──▶  FastAPI (/webhook)  ──▶  handlers
                             (verifies secret header)       │
                                                            ├─ storage layer (app/db.py)
                                                            │    • prod: Turso / libSQL (cloud SQLite)
                                                            │    • dev:  local SQLite file
                                                            │    projects · status history · flow state
                                                            └─ GitHub Contents API (completed-projects log)
```

- `app/main.py` — FastAPI app + `/webhook` endpoint (verifies Telegram's secret
  header). On startup it initialises the DB and **self-registers the webhook +
  command menu** (see below).
- `app/handlers.py` — command routing + guided flows.
- `app/db.py` — storage layer. The **same SQL** runs against two backends: cloud
  **libSQL/Turso** when `TURSO_DATABASE_URL` is set, otherwise a local stdlib
  `sqlite3` file. A small cursor adapter re-exposes libSQL's tuple rows as dicts
  so the query code is backend-agnostic.
- `app/github_log.py` — appends completed projects to the repo log via a commit.
- `app/reports.py` — message formatting.
- `app/telegram.py` — minimal async Telegram Bot API client.
- `scripts/set_webhook.py` — manual register/inspect/remove of the webhook
  (rarely needed now that the app self-registers; handy for debugging).

**Storage backends.** Development uses a local SQLite file at `DATABASE_PATH`.
Production sets `TURSO_DATABASE_URL` + `TURSO_AUTH_TOKEN`, and everything persists
in a remote libSQL database instead — this is what lets the bot run on a
**free-tier container with no persistent disk** and keep its data across deploys.
Switching backends requires **no code or SQL changes**, only environment
variables. Guided-flow state lives in the same store (not memory), so the bot is
safe across restarts and stateless workers.

**Webhook registration.** On startup `app/main.py` calls Telegram's `setWebhook`
itself, pointing at `PUBLIC_URL` (or Render's auto-injected `RENDER_EXTERNAL_URL`)
+ `/webhook`. So a fresh deploy wires itself up with no manual step. Set
`AUTO_SET_WEBHOOK=0` to disable (e.g. when driving the webhook yourself via a
local tunnel).

---

## Setup

### 1. Create the bot
1. In Telegram, message **@BotFather** → `/newbot` → follow prompts.
2. Copy the **bot token**.
3. (Optional but recommended) `/setprivacy` → **Disable**? No — keep privacy
   **enabled** so the bot only sees commands in groups, not all chatter. (This
   bot only acts on `/commands` in groups regardless.)

### 2. Create a GitHub token + log repo
1. Create (or pick) a repo to hold the log, e.g. `your-org/project-log`.
2. Create a **fine-grained personal access token** with **Contents: Read and
   write** scoped to that repo. Copy it.

### 3. Create a cloud database (Turso) — for production
A free-tier container has **no persistent disk**, so a local SQLite file would be
wiped on every deploy. In production, point the bot at a free **Turso / libSQL**
database instead:

1. Sign up at **[turso.tech](https://turso.tech)** (free, no card).
2. Create a group (pick a region near your host) and a database.
3. Copy the **database URL** (`libsql://<name>-<you>.turso.io`) and create a
   **read-write auth token**.

*(CLI equivalent: `turso db create project-bot`, then `turso db show --url
project-bot` and `turso db tokens create project-bot`.)*

Skip this for pure local development — without `TURSO_DATABASE_URL` the bot uses a
local SQLite file automatically.

### 4. Configure environment
Copy `.env.example` → `.env` and fill it in:

```bash
TELEGRAM_BOT_TOKEN=123456:ABC...
TELEGRAM_WEBHOOK_SECRET=$(python -c "import secrets; print(secrets.token_urlsafe(32))")

# --- Storage ---
# Production: use Turso (survives restarts without a disk).
TURSO_DATABASE_URL=libsql://your-db.turso.io
TURSO_AUTH_TOKEN=ey...
# Local dev only (used when TURSO_DATABASE_URL is unset):
DATABASE_PATH=./data/projects.db

# --- Deployment ---
# Optional: only needed if the host does NOT inject its own URL. On Render this
# is auto-detected from RENDER_EXTERNAL_URL, so you can leave it blank.
PUBLIC_URL=

# --- GitHub completed-projects log (optional) ---
GITHUB_TOKEN=github_pat_...
GITHUB_REPO=your-org/project-log
GITHUB_BRANCH=main
GITHUB_LOG_PATH=completed-projects.md

# --- Optional access control ---
ALLOWED_USER_IDS=            # who may create/update (blank = anyone who DMs)
ALLOWED_GROUP_CHAT_IDS=      # groups allowed to see /report (blank = any)
```

Find Telegram user/group IDs with **@userinfobot** (forward a message from the
group to it, or add it to the group).

### 5. Deploy
The bot **registers its own webhook on startup**, so there's no manual webhook
step — just deploy with the env vars set.

**Render (blueprint included):**
1. Push this repo to GitHub.
2. Render → **New + → Blueprint** → select the repo. The **free** plan is fine —
   no persistent disk is needed because storage lives in Turso.
3. In the dashboard, set the secret env vars: `TELEGRAM_BOT_TOKEN`,
   `TELEGRAM_WEBHOOK_SECRET`, `TURSO_DATABASE_URL`, `TURSO_AUTH_TOKEN` (and the
   GitHub / access-control ones if used). Leave `PUBLIC_URL` blank — Render's
   `RENDER_EXTERNAL_URL` is picked up automatically.
4. Deploy. On boot the app self-registers its webhook; watch the logs for
   `Webhook registered at https://…/webhook`.

**Any container host / VM:**
```bash
docker build -t project-bot .
docker run -d --env-file .env -p 8080:8080 project-bot   # PUBLIC_URL must be set
```
Put it behind HTTPS (a reverse proxy or the platform's TLS). Telegram webhooks
**require** a valid HTTPS URL. Set `PUBLIC_URL` to that URL if the platform
doesn't inject one.

> ⚠️ **Persistence.** With `TURSO_DATABASE_URL` set, all data lives in the cloud
> database and survives restarts, redeploys, and disk-less/serverless hosts. If
> you instead rely on the local SQLite file (`DATABASE_PATH`), the host **must**
> provide a persistent disk — ephemeral filesystems lose data between deploys.

**Manual webhook control (optional / debugging).** Startup handles registration,
but you can still drive it by hand:

```bash
python -m scripts.set_webhook set      # (re)register PUBLIC_URL/webhook + commands
python -m scripts.set_webhook info     # inspect what Telegram has stored
```
Set `AUTO_SET_WEBHOOK=0` to stop the app from self-registering (e.g. when using a
local tunnel).

That's it — DM the bot `/start`, then add it to your team group and try `/report`.

---

## Local development

Use **Python 3.12** to match the Docker image — the `libsql` wheel is published
for 3.10–3.13, so older interpreters (e.g. 3.9) fall back to a source build.

```bash
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# Run the offline behaviour tests (no network, no real bot needed):
python -m tests.smoke_test

# Run the server locally:
export $(grep -v '^#' .env | xargs)   # or set vars manually
uvicorn app.main:app --reload --port 8080
```

To test against real Telegram from your laptop, expose the port with a tunnel
(e.g. `cloudflared tunnel --url http://localhost:8080` or ngrok), set that HTTPS
URL as `PUBLIC_URL`, and run `python -m scripts.set_webhook set`.

---

## Notes & extension ideas

- The completed-projects log is a markdown table at `GITHUB_LOG_PATH`. Change the
  format in `app/github_log.py` (e.g. CSV) if you prefer.
- Full status history is kept in the `status_history` table — a good basis for a
  future `/history <id>` command or weekly digest.
- To restrict who can create/update, set `ALLOWED_USER_IDS`.
- To scope group reporting to one team group, set `ALLOWED_GROUP_CHAT_IDS`.
- A daily/weekly auto-report to the group is a natural next step (a scheduled
  job that calls the same report builder and posts to the group chat ID).

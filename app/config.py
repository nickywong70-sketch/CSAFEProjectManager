"""Central configuration loaded from environment variables.

All secrets and deployment-specific values live here so the rest of the code
never reads os.environ directly.
"""
from __future__ import annotations

import os
from functools import lru_cache


def _split_ids(raw: str | None) -> set[int]:
    if not raw:
        return set()
    out: set[int] = set()
    for part in raw.replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            out.add(int(part))
        except ValueError:
            # Ignore non-numeric entries rather than crashing on startup.
            continue
    return out


class Config:
    # --- Telegram ---
    BOT_TOKEN: str = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    # Shared secret Telegram sends back in the X-Telegram-Bot-Api-Secret-Token
    # header on every webhook call. We reject any request without it.
    WEBHOOK_SECRET: str = os.environ.get("TELEGRAM_WEBHOOK_SECRET", "")
    API_BASE: str = os.environ.get(
        "TELEGRAM_API_BASE", "https://api.telegram.org"
    )

    # --- Storage ---
    # Local SQLite file path. Used only when Turso is NOT configured
    # (i.e. local development). In production we use Turso (see below) because
    # a free-tier container has no persistent disk to hold this file.
    DATABASE_PATH: str = os.environ.get("DATABASE_PATH", "./data/projects.db")
    # Turso / libSQL (cloud SQLite). When TURSO_DATABASE_URL is set the app
    # stores everything in the remote libSQL database instead of a local file,
    # so data survives restarts and redeploys without a persistent disk.
    TURSO_DATABASE_URL: str = os.environ.get("TURSO_DATABASE_URL", "")
    TURSO_AUTH_TOKEN: str = os.environ.get("TURSO_AUTH_TOKEN", "")

    @property
    def use_turso(self) -> bool:
        return bool(self.TURSO_DATABASE_URL)

    # --- Access control ---
    # Telegram user IDs allowed to create/update projects in private chat.
    # Empty set == everyone who can DM the bot is allowed.
    ALLOWED_USER_IDS: set[int] = _split_ids(os.environ.get("ALLOWED_USER_IDS"))
    # Group chat IDs where /report and /status are permitted. Empty == any group.
    ALLOWED_GROUP_CHAT_IDS: set[int] = _split_ids(
        os.environ.get("ALLOWED_GROUP_CHAT_IDS")
    )

    # --- GitHub (completed-projects log) ---
    GITHUB_TOKEN: str = os.environ.get("GITHUB_TOKEN", "")
    GITHUB_REPO: str = os.environ.get("GITHUB_REPO", "")  # "owner/repo"
    GITHUB_BRANCH: str = os.environ.get("GITHUB_BRANCH", "main")
    GITHUB_LOG_PATH: str = os.environ.get(
        "GITHUB_LOG_PATH", "completed-projects.md"
    )
    GITHUB_API_BASE: str = os.environ.get(
        "GITHUB_API_BASE", "https://api.github.com"
    )

    # --- Deployment ---
    # Public HTTPS base URL of this service, e.g. https://bot.example.com.
    # On Render this is injected automatically as RENDER_EXTERNAL_URL, so an
    # explicit PUBLIC_URL is optional there. PUBLIC_URL wins if both are set.
    PUBLIC_URL: str = (
        os.environ.get("PUBLIC_URL")
        or os.environ.get("RENDER_EXTERNAL_URL", "")
    )
    # Register the Telegram webhook automatically on startup. Set to "0"/"false"
    # to disable (e.g. when running behind a tunnel you manage yourself).
    AUTO_SET_WEBHOOK: bool = os.environ.get(
        "AUTO_SET_WEBHOOK", "1"
    ).strip().lower() not in ("0", "false", "no", "")

    @property
    def github_enabled(self) -> bool:
        return bool(self.GITHUB_TOKEN and self.GITHUB_REPO)

    def require_telegram(self) -> None:
        if not self.BOT_TOKEN:
            raise RuntimeError("TELEGRAM_BOT_TOKEN is not set")


@lru_cache
def get_config() -> Config:
    return Config()

"""One-off helper to register / inspect / remove the Telegram webhook.

Usage:
    python -m scripts.set_webhook set      # register PUBLIC_URL/webhook
    python -m scripts.set_webhook info     # show current webhook status
    python -m scripts.set_webhook delete   # remove the webhook
    python -m scripts.set_webhook commands # (re)publish the / command menu

Reads config from the same environment variables as the app. Requires:
    TELEGRAM_BOT_TOKEN, TELEGRAM_WEBHOOK_SECRET, PUBLIC_URL
"""
from __future__ import annotations

import asyncio
import sys

import httpx

# Allow running as `python scripts/set_webhook.py` too.
if __package__ in (None, ""):
    import os

    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import telegram  # noqa: E402
from app.config import get_config  # noqa: E402


async def _info() -> None:
    cfg = get_config()
    url = f"{cfg.API_BASE}/bot{cfg.BOT_TOKEN}/getWebhookInfo"
    async with httpx.AsyncClient(timeout=20) as client:
        resp = await client.get(url)
    print(resp.json())


async def main() -> None:
    cfg = get_config()
    cfg.require_telegram()
    action = sys.argv[1] if len(sys.argv) > 1 else "set"

    if action == "set":
        if not cfg.PUBLIC_URL:
            raise SystemExit("PUBLIC_URL is not set (e.g. https://bot.example.com)")
        if not cfg.WEBHOOK_SECRET:
            raise SystemExit("TELEGRAM_WEBHOOK_SECRET is not set")
        webhook_url = cfg.PUBLIC_URL.rstrip("/") + "/webhook"
        result = await telegram.set_webhook(webhook_url, cfg.WEBHOOK_SECRET)
        print("setWebhook:", result)
        print("setMyCommands:", await telegram.set_my_commands())
        me = await telegram.get_me()
        print("Bot:", me.get("username"))
    elif action == "info":
        await _info()
    elif action == "delete":
        print("deleteWebhook:", await telegram.delete_webhook())
    elif action == "commands":
        print("setMyCommands:", await telegram.set_my_commands())
    else:
        raise SystemExit(f"Unknown action: {action}")


if __name__ == "__main__":
    asyncio.run(main())

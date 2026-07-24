"""FastAPI application exposing the Telegram webhook endpoint.

Deploy this as a container (Render / Railway / Fly.io / your own VM) behind
HTTPS. Point Telegram's webhook at POST /webhook using scripts/set_webhook.py.
"""
from __future__ import annotations

import logging
from typing import Optional

from fastapi import FastAPI, Header, HTTPException, Request

from . import db, handlers
from .config import get_config

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("project-bot")

app = FastAPI(title="Telegram Project Tracker Bot")


@app.on_event("startup")
async def _startup() -> None:
    cfg = get_config()
    cfg.require_telegram()
    db.init_db()
    logger.info("Database ready at %s", cfg.DATABASE_PATH)
    logger.info("GitHub logging enabled: %s", cfg.github_enabled)


@app.get("/")
async def root() -> dict[str, str]:
    return {"status": "ok", "service": "telegram-project-bot"}


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "healthy"}


@app.post("/webhook")
async def webhook(
    request: Request,
    x_telegram_bot_api_secret_token: Optional[str] = Header(default=None),
) -> dict:
    cfg = get_config()

    # Verify the shared secret Telegram echoes back on every call.
    if cfg.WEBHOOK_SECRET:
        if x_telegram_bot_api_secret_token != cfg.WEBHOOK_SECRET:
            raise HTTPException(status_code=403, detail="bad secret token")

    try:
        update = await request.json()
    except Exception:  # noqa: BLE001
        raise HTTPException(status_code=400, detail="invalid JSON")

    # Process, but never surface an error to Telegram (it would retry forever).
    try:
        await handlers.handle_update(update)
    except Exception:  # noqa: BLE001
        logger.exception("Error handling update: %s", update)

    return {"ok": True}

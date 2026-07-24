"""FastAPI application exposing the Telegram webhook endpoint.

Deploy this as a container (Render / Railway / Fly.io / your own VM) behind
HTTPS. Point Telegram's webhook at POST /webhook using scripts/set_webhook.py.
"""
from __future__ import annotations

import logging
from typing import Optional

from fastapi import FastAPI, Header, HTTPException, Request

from . import db, handlers, telegram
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
    await _register_webhook(cfg)


async def _register_webhook(cfg) -> None:
    """Self-register the Telegram webhook so deploying is fully self-contained.

    Runs on startup; no local script needed. Non-fatal: a transient Telegram
    error must not take the whole service down, so we log and carry on.
    """
    if not cfg.AUTO_SET_WEBHOOK:
        logger.info("AUTO_SET_WEBHOOK disabled; skipping webhook registration")
        return
    if not cfg.PUBLIC_URL:
        logger.warning(
            "No PUBLIC_URL / RENDER_EXTERNAL_URL; cannot self-register webhook"
        )
        return
    if not cfg.WEBHOOK_SECRET:
        logger.warning("No TELEGRAM_WEBHOOK_SECRET set; skipping webhook registration")
        return
    webhook_url = cfg.PUBLIC_URL.rstrip("/") + "/webhook"
    try:
        await telegram.set_webhook(webhook_url, cfg.WEBHOOK_SECRET)
        await telegram.set_my_commands()
        logger.info("Webhook registered at %s", webhook_url)
    except Exception:  # noqa: BLE001
        logger.exception("Failed to register webhook at %s", webhook_url)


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

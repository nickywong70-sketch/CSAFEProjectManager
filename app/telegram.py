"""Thin async client for the Telegram Bot API.

Only the handful of methods this bot needs. Uses httpx so it works fine inside
FastAPI's async request handlers.
"""
from __future__ import annotations

from typing import Any, Optional

import httpx

from .config import get_config


def _url(method: str) -> str:
    cfg = get_config()
    return f"{cfg.API_BASE}/bot{cfg.BOT_TOKEN}/{method}"


async def _post(method: str, payload: dict[str, Any]) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=20) as client:
        resp = await client.post(_url(method), json=payload)
        data = resp.json()
    if not data.get("ok"):
        raise RuntimeError(f"Telegram API error on {method}: {data}")
    return data.get("result", {})


async def send_message(
    chat_id: int,
    text: str,
    *,
    reply_markup: Optional[dict[str, Any]] = None,
    parse_mode: str = "HTML",
    disable_web_page_preview: bool = True,
    reply_to_message_id: Optional[int] = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": parse_mode,
        "disable_web_page_preview": disable_web_page_preview,
    }
    if reply_markup is not None:
        payload["reply_markup"] = reply_markup
    if reply_to_message_id is not None:
        payload["reply_to_message_id"] = reply_to_message_id
    return await _post("sendMessage", payload)


def reply_keyboard(rows: list[list[str]], one_time: bool = True) -> dict[str, Any]:
    """Build a simple reply keyboard (tap-to-send buttons)."""
    return {
        "keyboard": [[{"text": t} for t in row] for row in rows],
        "one_time_keyboard": one_time,
        "resize_keyboard": True,
        "input_field_placeholder": "Tap an option or type…",
    }


def remove_keyboard() -> dict[str, Any]:
    return {"remove_keyboard": True}


# --- Setup / teardown helpers used by scripts/set_webhook.py ---

async def set_webhook(url: str, secret: str) -> dict[str, Any]:
    return await _post(
        "setWebhook",
        {
            "url": url,
            "secret_token": secret,
            "allowed_updates": ["message", "edited_message"],
            "drop_pending_updates": True,
        },
    )


async def delete_webhook() -> dict[str, Any]:
    return await _post("deleteWebhook", {"drop_pending_updates": False})


async def get_me() -> dict[str, Any]:
    return await _post("getMe", {})


async def set_my_commands() -> dict[str, Any]:
    """Register the command list so Telegram shows the / menu."""
    commands = [
        {"command": "new", "description": "Create a new project (DM)"},
        {"command": "update", "description": "Update a project's status (DM)"},
        {"command": "complete", "description": "Mark a project completed (DM)"},
        {"command": "list", "description": "List ongoing projects"},
        {"command": "report", "description": "Status report of ongoing projects"},
        {"command": "project", "description": "Show one project's detail"},
        {"command": "cancel", "description": "Cancel the current action"},
        {"command": "help", "description": "How to use this bot"},
    ]
    return await _post("setMyCommands", {"commands": commands})

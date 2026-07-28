"""Command routing and multi-step conversation flows.

Design:
  * Private (DM) chat  -> full control: create, update, complete, list, report.
  * Group / supergroup -> read-only: /report, /list, /project. Mutating
    commands politely redirect the user to DM the bot.
  * Multi-step flows (/new, /update) persist their state in SQLite so the bot
    stays stateless between webhook invocations (serverless-friendly).
"""
from __future__ import annotations

import html
from typing import Any, Optional

from . import db, github_log
from .config import get_config
from .reports import build_report, project_detail, project_line
from .telegram import reply_keyboard, remove_keyboard, send_message

CANCEL_HINT = "Send /cancel to stop."

# Shown when a user types a project number that isn't in the current list.
def _bad_number(pos: int) -> str:
    return f"No project #{pos}. Use /list to see the current numbers."


def _annotate_positions(
    projects: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Attach each project's 1-based UI number (its position). Expects the list
    already in position order (db.ongoing_ordered)."""
    for i, p in enumerate(projects, start=1):
        p["no"] = i
    return projects

# Commands that break out of an in-progress flow when issued mid-flow.
# (/cancel and /skip are intentionally excluded — the flow handles those.)
_HARD_COMMANDS = {
    "new", "update", "complete", "edit", "due", "report", "status",
    "list", "projects", "project", "help", "start",
}


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------

async def handle_update(update: dict[str, Any]) -> None:
    message = update.get("message") or update.get("edited_message")
    if not message:
        return
    chat = message.get("chat", {})
    from_user = message.get("from", {})
    text = (message.get("text") or "").strip()
    if not text or not from_user:
        return

    ctx = {
        "chat_id": chat.get("id"),
        "chat_type": chat.get("type"),  # private | group | supergroup
        "user_id": from_user.get("id"),
        "user_name": _display_name(from_user),
        "message_id": message.get("id") or message.get("message_id"),
    }

    is_private = ctx["chat_type"] == "private"

    # In groups, only react to explicit commands aimed at the bot; ignore chatter.
    if not is_private and not text.startswith("/"):
        return

    command, args = _parse_command(text)

    # An in-progress flow (DM only) captures its own input — including flow
    # controls like /skip. A "hard" command (e.g. /report, /new) escapes the
    # flow: we clear it and run the new command fresh.
    if is_private:
        state = db.get_state(ctx["chat_id"], ctx["user_id"])
        if state:
            if command in _HARD_COMMANDS:
                db.clear_state(ctx["chat_id"], ctx["user_id"])
            else:
                await _continue_flow(ctx, state, text)
                return

    if command is None:
        # Non-command text in a group, or DM with no active flow.
        if is_private:
            await send_message(
                ctx["chat_id"],
                "Not sure what you mean. Send /help to see what I can do.",
            )
        return

    await _dispatch(ctx, command, args, is_private)


# --------------------------------------------------------------------------
# Dispatch
# --------------------------------------------------------------------------

async def _dispatch(
    ctx: dict[str, Any], command: str, args: str, is_private: bool
) -> None:
    cid = ctx["chat_id"]

    if command in ("start", "help"):
        await send_message(cid, _help_text(is_private))
        return

    if command == "cancel":
        db.clear_state(cid, ctx["user_id"])
        await send_message(
            cid, "Okay, cancelled.", reply_markup=remove_keyboard()
        )
        return

    if command in ("report", "status"):
        await _cmd_report(ctx, is_private)
        return

    if command in ("list", "projects"):
        await _cmd_list(ctx)
        return

    if command == "project":
        await _cmd_project(ctx, args)
        return

    # --- Mutating commands: DM only ---
    if command in ("new", "update", "complete", "edit", "due"):
        if not is_private:
            await send_message(
                cid,
                "🔒 That command only works in a private chat with me. "
                "DM me to create or update projects.",
            )
            return
        if not _user_allowed(ctx["user_id"]):
            await send_message(
                cid,
                "⛔️ You're not authorised to modify projects. "
                "Ask an admin to add your Telegram ID to the allow-list.",
            )
            return
        if command == "new":
            await _start_new_flow(ctx)
        elif command == "update":
            await _start_update_flow(ctx, args)
        elif command == "complete":
            await _cmd_complete(ctx, args)
        elif command == "edit":
            await _cmd_edit(ctx, args)
        elif command == "due":
            await _start_due_flow(ctx, args)
        return

    await send_message(cid, "Unknown command. Send /help.")


# --------------------------------------------------------------------------
# Read commands
# --------------------------------------------------------------------------

async def _cmd_report(ctx: dict[str, Any], is_private: bool) -> None:
    cid = ctx["chat_id"]
    cfg = get_config()
    if not is_private and cfg.ALLOWED_GROUP_CHAT_IDS:
        if cid not in cfg.ALLOWED_GROUP_CHAT_IDS:
            await send_message(
                cid, "This group isn't authorised for project reports."
            )
            return
    projects = _annotate_positions(db.ongoing_ordered())
    await send_message(cid, build_report(projects))


async def _cmd_list(ctx: dict[str, Any]) -> None:
    cid = ctx["chat_id"]
    projects = _annotate_positions(db.ongoing_ordered())
    if not projects:
        await send_message(cid, "No ongoing projects yet.")
        return
    lines = ["<b>Ongoing projects</b>\n"]
    lines += [project_line(p) for p in projects]
    lines.append("\nUse <code>/project &lt;number&gt;</code> for detail.")
    await send_message(cid, "\n".join(lines))


async def _cmd_project(ctx: dict[str, Any], args: str) -> None:
    cid = ctx["chat_id"]
    pos = _parse_int(args)
    if pos is None:
        await send_message(cid, "Usage: <code>/project &lt;number&gt;</code>")
        return
    pid = db.resolve_position(pos)
    if pid is None:
        await send_message(cid, _bad_number(pos))
        return
    project = db.get_project(pid)
    project["no"] = pos
    await send_message(cid, project_detail(project))


# --------------------------------------------------------------------------
# /complete (one-shot)
# --------------------------------------------------------------------------

async def _cmd_complete(ctx: dict[str, Any], args: str) -> None:
    cid = ctx["chat_id"]
    pos = _parse_int(args)
    if pos is None:
        await send_message(
            cid, "Usage: <code>/complete &lt;number&gt;</code>"
        )
        return
    pid = db.resolve_position(pos)
    if pid is None:
        await send_message(cid, _bad_number(pos))
        return
    await _apply_status(ctx, pid, "Completed", note="")


# --------------------------------------------------------------------------
# /edit <id> <field> <value>
# --------------------------------------------------------------------------

async def _cmd_edit(ctx: dict[str, Any], args: str) -> None:
    cid = ctx["chat_id"]
    parts = args.split(maxsplit=2)
    valid_fields = {"name", "description", "owner", "priority", "due", "due_date"}
    if len(parts) < 3 or not parts[0].lstrip("#").isdigit():
        await send_message(
            cid,
            "Usage: <code>/edit &lt;number&gt; &lt;field&gt; &lt;value&gt;</code>\n"
            "Fields: name, description, owner, priority, due",
        )
        return
    pos = int(parts[0].lstrip("#"))
    field = parts[1].lower()
    value = parts[2].strip()
    if field == "due":
        field = "due_date"
    if field not in {"name", "description", "owner", "priority", "due_date"}:
        await send_message(cid, "Editable fields: name, description, owner, priority, due")
        return
    pid = db.resolve_position(pos)
    if pid is None:
        await send_message(cid, _bad_number(pos))
        return
    db.edit_field(pid, field, value)
    await send_message(cid, f"✏️ Updated #{pos} {field}.")


# --------------------------------------------------------------------------
# /due  -- set/change a due date (one-shot + guided)
# --------------------------------------------------------------------------

# Words that clear a due date rather than setting it.
_CLEAR_WORDS = {"/clear", "clear", "-", "none", "remove"}


def _is_clear(raw: str) -> bool:
    return raw.strip().lower() in _CLEAR_WORDS


async def _start_due_flow(ctx: dict[str, Any], args: str) -> None:
    cid = ctx["chat_id"]
    parts = args.split(maxsplit=1) if args else []

    # One-shot form: /due 3 2026-09-01  (or /due 3 with no date -> ask).
    if parts and parts[0].lstrip("#").isdigit():
        pos = int(parts[0].lstrip("#"))
        pid = db.resolve_position(pos)
        if pid is None:
            await send_message(cid, _bad_number(pos))
            return
        if len(parts) >= 2:
            await _apply_due(ctx, pid, parts[1])
            return
        # Only a number given -> jump straight to entering the date.
        db.set_state(cid, ctx["user_id"], "due", "date", {"project_id": pid})
        await _ask_due(ctx, pid)
        return

    # Guided: show ongoing projects and ask which one.
    projects = _annotate_positions(db.ongoing_ordered())
    if not projects:
        await send_message(cid, "No ongoing projects. Create one with /new.")
        return
    lines = ["📅 <b>Set a due date</b>\n\nReply with the project <b>number</b>:\n"]
    lines += [project_line(p) for p in projects]
    lines.append(f"\n<i>{CANCEL_HINT}</i>")
    db.set_state(cid, ctx["user_id"], "due", "pick", {})
    await send_message(cid, "\n".join(lines), reply_markup=remove_keyboard())


async def _continue_due(
    ctx: dict[str, Any], state: dict[str, Any], text: str
) -> None:
    cid = ctx["chat_id"]
    step = state["step"]
    data = state["data"]

    if step == "pick":
        pid = db.resolve_position(_parse_int(text))
        if pid is None:
            await send_message(
                cid, "Please reply with a valid project number from the list."
            )
            return
        data["project_id"] = pid
        db.set_state(cid, ctx["user_id"], "due", "date", data)
        await _ask_due(ctx, pid)
        return

    if step == "date":
        pid = data["project_id"]
        db.clear_state(cid, ctx["user_id"])
        await _apply_due(ctx, pid, text)
        return


async def _ask_due(ctx: dict[str, Any], pid: int) -> None:
    project = db.get_project(pid)
    name = html.escape(project["name"]) if project else str(pid)
    pos = db.position_of(pid)
    label = f"#{pos} " if pos else ""
    current = (project.get("due_date") if project else "") or ""
    current_line = f"\nCurrently: <b>{html.escape(current)}</b>" if current else ""
    await send_message(
        ctx["chat_id"],
        f"📅 New due date for <b>{label}{name}</b>?"
        f"{current_line}\n\n"
        "e.g. <code>2026-09-01</code> or 'end of Q3'. "
        "Send /clear to remove it.",
        reply_markup=remove_keyboard(),
    )


async def _apply_due(ctx: dict[str, Any], pid: int, raw: str) -> None:
    cid = ctx["chat_id"]
    clearing = _is_clear(raw)
    value = "" if clearing else raw.strip()
    if not db.edit_field(pid, "due_date", value):
        await send_message(cid, "That project no longer exists.")
        return
    project = db.get_project(pid)
    name = html.escape(project["name"]) if project else str(pid)
    pos = db.position_of(pid)
    label = f"#{pos} " if pos else ""
    if clearing or not value:
        body = "due date cleared"
    else:
        body = f"due date set to <b>{html.escape(value)}</b>"
    await send_message(
        cid,
        f"📅 <b>{label}{name}</b> — {body}",
        reply_markup=remove_keyboard(),
    )


# --------------------------------------------------------------------------
# /new  -- guided flow
# --------------------------------------------------------------------------

_NEW_STEPS = ["name", "description", "owner", "priority", "due"]


async def _start_new_flow(ctx: dict[str, Any]) -> None:
    db.set_state(ctx["chat_id"], ctx["user_id"], "new", "name", {})
    await send_message(
        ctx["chat_id"],
        "🆕 <b>New project</b>\n\nWhat's the project name?\n\n"
        f"<i>{CANCEL_HINT}</i>",
        reply_markup=remove_keyboard(),
    )


async def _continue_new(
    ctx: dict[str, Any], state: dict[str, Any], text: str
) -> None:
    cid = ctx["chat_id"]
    step = state["step"]
    data = state["data"]
    skip = text.strip().lower() in ("/skip", "skip", "-")

    if step == "name":
        if skip or not text.strip():
            await send_message(cid, "A name is required. What's the project name?")
            return
        data["name"] = text.strip()
        db.set_state(cid, ctx["user_id"], "new", "description", data)
        await send_message(
            cid,
            "Great. Add a short description, or send /skip.",
        )
        return

    if step == "description":
        data["description"] = "" if skip else text.strip()
        db.set_state(cid, ctx["user_id"], "new", "owner", data)
        await send_message(cid, "Who owns this? (name/handle), or /skip.")
        return

    if step == "owner":
        data["owner"] = "" if skip else text.strip()
        db.set_state(cid, ctx["user_id"], "new", "priority", data)
        await send_message(
            cid,
            "Priority?",
            reply_markup=reply_keyboard([["High", "Medium", "Low"], ["/skip"]]),
        )
        return

    if step == "priority":
        data["priority"] = "" if skip else text.strip().lower()
        db.set_state(cid, ctx["user_id"], "new", "due", data)
        await send_message(
            cid,
            "Due date? (e.g. 2026-08-15 or 'end of Q3'), or /skip.",
            reply_markup=remove_keyboard(),
        )
        return

    if step == "due":
        data["due"] = "" if skip else text.strip()
        # Persist.
        pid = db.create_project(
            name=data["name"],
            description=data.get("description", ""),
            owner=data.get("owner", ""),
            priority=data.get("priority", ""),
            due_date=data.get("due", ""),
            created_by=ctx["user_id"],
            created_by_name=ctx["user_name"],
        )
        db.clear_state(cid, ctx["user_id"])
        project = db.get_project(pid)
        pos = db.position_of(pid)
        project["no"] = pos
        await send_message(
            cid,
            "✅ <b>Project created!</b>\n\n" + project_detail(project) +
            "\n\nUpdate it anytime with "
            f"<code>/update {pos}</code>.",
            reply_markup=remove_keyboard(),
        )
        return


# --------------------------------------------------------------------------
# /update  -- guided flow (also supports one-shot: /update <id> <status> [note])
# --------------------------------------------------------------------------

async def _start_update_flow(ctx: dict[str, Any], args: str) -> None:
    cid = ctx["chat_id"]
    parts = args.split(maxsplit=2) if args else []

    # One-shot form: /update 3 in progress optional note
    if parts and parts[0].lstrip("#").isdigit():
        pos = int(parts[0].lstrip("#"))
        pid = db.resolve_position(pos)
        if pid is None:
            await send_message(cid, _bad_number(pos))
            return
        if len(parts) >= 2:
            # Greedily parse a (possibly multi-word) status + trailing note.
            remainder = args[len(parts[0]):].strip()
            status, note = _extract_status(remainder)
            if status:
                await _apply_status(ctx, pid, status, note=note)
                return
        # Only a number given -> jump straight to status selection.
        db.set_state(
            cid, ctx["user_id"], "update", "status", {"project_id": pid}
        )
        await _ask_status(ctx, pid)
        return

    # Guided: show ongoing projects and ask which one.
    projects = _annotate_positions(db.ongoing_ordered())
    if not projects:
        await send_message(cid, "No ongoing projects to update. Create one with /new.")
        return
    lines = ["🔧 <b>Update a project</b>\n\nReply with the project <b>number</b>:\n"]
    lines += [project_line(p) for p in projects]
    lines.append(f"\n<i>{CANCEL_HINT}</i>")
    db.set_state(cid, ctx["user_id"], "update", "pick", {})
    await send_message(cid, "\n".join(lines), reply_markup=remove_keyboard())


async def _continue_update(
    ctx: dict[str, Any], state: dict[str, Any], text: str
) -> None:
    cid = ctx["chat_id"]
    step = state["step"]
    data = state["data"]

    if step == "pick":
        pid = db.resolve_position(_parse_int(text))
        if pid is None:
            await send_message(cid, "Please reply with a valid project number from the list.")
            return
        data["project_id"] = pid
        db.set_state(cid, ctx["user_id"], "update", "status", data)
        await _ask_status(ctx, pid)
        return

    if step == "status":
        status = db.normalize_status(text)
        if not status:
            await send_message(
                cid,
                "Didn't recognise that status. Tap one of the buttons or type "
                "e.g. 'In Progress'.",
            )
            return
        data["status"] = status
        db.set_state(cid, ctx["user_id"], "update", "note", data)
        await send_message(
            cid,
            "Add a note about this change, or /skip.",
            reply_markup=remove_keyboard(),
        )
        return

    if step == "note":
        note = "" if text.strip().lower() in ("/skip", "skip", "-") else text.strip()
        pid = data["project_id"]
        status = data["status"]
        db.clear_state(cid, ctx["user_id"])
        await _apply_status(ctx, pid, status, note=note)
        return


async def _ask_status(ctx: dict[str, Any], pid: int) -> None:
    project = db.get_project(pid)
    name = html.escape(project["name"]) if project else str(pid)
    pos = db.position_of(pid)
    label = f"#{pos} " if pos else ""
    await send_message(
        ctx["chat_id"],
        f"New status for <b>{label}{name}</b>?",
        reply_markup=reply_keyboard(
            [["In Progress", "Blocked"], ["On Hold", "Not Started"], ["Completed"]]
        ),
    )


# --------------------------------------------------------------------------
# Apply a status change (+ GitHub log on completion)
# --------------------------------------------------------------------------

async def _apply_status(
    ctx: dict[str, Any], pid: int, status: str, *, note: str
) -> None:
    cid = ctx["chat_id"]
    updated = db.update_status(
        project_id=pid,
        new_status=status,
        note=note,
        changed_by=ctx["user_id"],
        changed_by_name=ctx["user_name"],
    )
    if updated is None:
        await send_message(cid, "That project no longer exists.")
        return

    # A just-completed project has no position; otherwise show its current one.
    pos = db.position_of(pid)
    label = f"#{pos} " if pos else ""
    note_suffix = f"\nNote: {html.escape(note)}" if note else ""
    await send_message(
        cid,
        f"✅ <b>{label}{html.escape(updated['name'])}</b> → "
        f"<b>{html.escape(status)}</b>{note_suffix}",
        reply_markup=remove_keyboard(),
    )

    if status == "Completed":
        await _log_completion(ctx, updated)


async def _log_completion(ctx: dict[str, Any], project: dict[str, Any]) -> None:
    cid = ctx["chat_id"]
    cfg = get_config()
    if not cfg.github_enabled:
        await send_message(
            cid,
            "ℹ️ GitHub logging isn't configured, so this completion wasn't "
            "pushed to a repo. (Set GITHUB_TOKEN and GITHUB_REPO to enable.)",
        )
        return
    try:
        commit_url = await github_log.append_completed(
            project, completed_by=ctx["user_name"]
        )
    except github_log.GitHubLogError as exc:
        await send_message(
            cid,
            "⚠️ Marked complete, but logging to GitHub failed:\n"
            f"<code>{html.escape(str(exc)[:300])}</code>",
        )
        return
    if commit_url:
        await send_message(
            cid,
            f"📦 Logged to repo → <a href=\"{html.escape(commit_url)}\">commit</a>",
        )


# --------------------------------------------------------------------------
# Flow router
# --------------------------------------------------------------------------

async def _continue_flow(
    ctx: dict[str, Any], state: dict[str, Any], text: str
) -> None:
    # Allow /cancel to interrupt any flow.
    if text.strip().lower() in ("/cancel", "cancel"):
        db.clear_state(ctx["chat_id"], ctx["user_id"])
        await send_message(
            ctx["chat_id"], "Okay, cancelled.", reply_markup=remove_keyboard()
        )
        return
    if state["flow"] == "new":
        await _continue_new(ctx, state, text)
    elif state["flow"] == "update":
        await _continue_update(ctx, state, text)
    elif state["flow"] == "due":
        await _continue_due(ctx, state, text)
    else:
        db.clear_state(ctx["chat_id"], ctx["user_id"])


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

def _parse_command(text: str) -> tuple[Optional[str], str]:
    if not text.startswith("/"):
        return None, ""
    head, _, rest = text.partition(" ")
    cmd = head[1:]
    # Strip @BotName suffix used in groups (e.g. /report@MyBot).
    if "@" in cmd:
        cmd = cmd.split("@", 1)[0]
    return cmd.lower(), rest.strip()


def _parse_int(text: str) -> Optional[int]:
    text = (text or "").strip().lstrip("#")
    try:
        return int(text.split()[0]) if text else None
    except (ValueError, IndexError):
        return None


def _extract_status(text: str) -> tuple[Optional[str], str]:
    """From a free string, pull out a leading status (possibly multi-word) and
    return (status, remaining note)."""
    text = text.strip()
    if not text:
        return None, ""
    words = text.split()
    # Try longest match first (up to 2 words: "in progress", "on hold", "not started").
    for n in (2, 1):
        if len(words) >= n:
            candidate = " ".join(words[:n])
            status = db.normalize_status(candidate)
            if status:
                note = " ".join(words[n:]).strip()
                return status, note
    return None, text


def _user_allowed(user_id: Optional[int]) -> bool:
    cfg = get_config()
    if not cfg.ALLOWED_USER_IDS:
        return True
    return user_id in cfg.ALLOWED_USER_IDS


def _display_name(user: dict[str, Any]) -> str:
    name = " ".join(
        filter(None, [user.get("first_name"), user.get("last_name")])
    ).strip()
    if not name:
        name = user.get("username") or f"user{user.get('id')}"
    return name


def _help_text(is_private: bool) -> str:
    if is_private:
        return (
            "👋 <b>Project Tracker Bot</b>\n\n"
            "<b>Manage projects (here in DM):</b>\n"
            "• /new — create a project (guided)\n"
            "• /update — update a project's status (guided)\n"
            "   ↳ quick form: <code>/update 3 in progress fixed the API</code>\n"
            "• /complete &lt;number&gt; — mark done (logs to GitHub)\n"
            "• /due &lt;number&gt; &lt;date&gt; — set/change a due date "
            "(<code>/due</code> to pick; <code>/clear</code> to remove)\n"
            "• /edit &lt;number&gt; &lt;field&gt; &lt;value&gt; — fix a detail\n\n"
            "<b>View (works everywhere):</b>\n"
            "• /report — status report of ongoing projects\n"
            "• /list — quick list of ongoing projects\n"
            "• /project &lt;number&gt; — full detail on one project\n\n"
            "<i>Numbers are positions in /list and shift as projects "
            "complete.</i>\n\n"
            "• /cancel — stop the current action\n\n"
            "<i>In your team group, use /report to see everything at a glance.</i>"
        )
    return (
        "👋 <b>Project Tracker Bot</b>\n\n"
        "In this group you can view status:\n"
        "• /report — full status of all ongoing projects\n"
        "• /list — quick list\n"
        "• /project &lt;number&gt; — one project's detail\n\n"
        "To <b>create or update</b> projects, open a private chat with me."
    )

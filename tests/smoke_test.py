"""Offline smoke test: drives handlers.handle_update with fake Telegram
updates, capturing outgoing messages instead of hitting the network.

Run:  python -m tests.smoke_test
Exits non-zero on failure.
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile

# Configure env BEFORE importing the app so config picks it up.
_tmpdb = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_tmpdb.close()
os.environ["TELEGRAM_BOT_TOKEN"] = "test:token"
os.environ["DATABASE_PATH"] = _tmpdb.name
# Enable GitHub logging so the code path runs; the network call is mocked below.
os.environ["GITHUB_TOKEN"] = "test-token"
os.environ["GITHUB_REPO"] = "example/repo"
os.environ.pop("ALLOWED_USER_IDS", None)

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import db, handlers  # noqa: E402
from app import github_log  # noqa: E402

SENT: list[dict] = []
LOGGED: list[dict] = []


async def _fake_send(chat_id, text, **kwargs):
    SENT.append({"chat_id": chat_id, "text": text, **kwargs})
    return {"message_id": len(SENT)}


async def _fake_log(project, completed_by):
    LOGGED.append({"project": project, "by": completed_by})
    return "https://github.com/example/repo/commit/abc123"


# Patch outgoing side effects.
handlers.send_message = _fake_send  # type: ignore
handlers.github_log.append_completed = _fake_log  # type: ignore


PRIVATE_CHAT = 1001
GROUP_CHAT = -500900
USER = {"id": 42, "first_name": "Nicky", "username": "nicky"}


def _msg(text, chat_id=PRIVATE_CHAT, chat_type="private", user=USER):
    return {
        "message": {
            "message_id": len(SENT) + 1,
            "text": text,
            "chat": {"id": chat_id, "type": chat_type},
            "from": user,
        }
    }


def last() -> str:
    return SENT[-1]["text"] if SENT else ""


def expect(cond: bool, label: str) -> None:
    status = "PASS" if cond else "FAIL"
    print(f"  [{status}] {label}")
    if not cond:
        print(f"        last message: {last()!r}")
        raise SystemExit(1)


async def run() -> None:
    db.init_db()

    print("1. Help in private")
    await handlers.handle_update(_msg("/start"))
    expect("Project Tracker Bot" in last(), "greets in DM")

    print("2. Guided /new flow")
    await handlers.handle_update(_msg("/new"))
    expect("project name" in last().lower(), "asks for name")
    await handlers.handle_update(_msg("Website Redesign"))
    expect("description" in last().lower(), "asks for description")
    await handlers.handle_update(_msg("/skip"))
    expect("owns" in last().lower(), "asks for owner")
    await handlers.handle_update(_msg("Alice"))
    expect("priority" in last().lower(), "asks for priority")
    await handlers.handle_update(_msg("High"))
    expect("due" in last().lower(), "asks for due date")
    await handlers.handle_update(_msg("2026-09-01"))
    expect("created" in last().lower(), "confirms creation")
    projects = db.list_projects()
    expect(len(projects) == 1, "one project stored")
    expect(projects[0]["name"] == "Website Redesign", "name persisted")
    expect(projects[0]["owner"] == "Alice", "owner persisted")
    pid = projects[0]["id"]

    print("3. Second project via one-shot friendliness")
    await handlers.handle_update(_msg("/new"))
    await handlers.handle_update(_msg("API Migration"))
    await handlers.handle_update(_msg("Move to v2"))
    await handlers.handle_update(_msg("Bob"))
    await handlers.handle_update(_msg("/skip"))
    await handlers.handle_update(_msg("/skip"))
    expect(len(db.list_projects()) == 2, "two projects stored")
    pid2 = next(p["id"] for p in db.list_projects() if p["name"] == "API Migration")

    print("4. One-shot /update with multi-word status + note")
    await handlers.handle_update(_msg(f"/update {pid} in progress kicked off design"))
    proj = db.get_project(pid)
    expect(proj["status"] == "In Progress", "status set to In Progress")
    expect("In Progress" in last(), "confirms new status")

    print("4b. /due one-shot: set, free-text, and clear")
    await handlers.handle_update(_msg(f"/due {pid} 2026-12-31"))
    expect(db.get_project(pid)["due_date"] == "2026-12-31", "due date set")
    expect("due date set" in last().lower(), "confirms due date set")
    await handlers.handle_update(_msg(f"/due {pid} end of Q3"))
    expect(db.get_project(pid)["due_date"] == "end of Q3", "free-text due stored verbatim")
    await handlers.handle_update(_msg(f"/due {pid} clear"))
    expect(db.get_project(pid)["due_date"] == "", "due date cleared")
    expect("cleared" in last().lower(), "confirms due date cleared")

    print("4c. /due guided flow")
    await handlers.handle_update(_msg("/due"))
    expect("number" in last().lower(), "guided /due asks for a number")
    await handlers.handle_update(_msg("1"))
    expect("due date" in last().lower(), "guided /due asks for a date")
    await handlers.handle_update(_msg("2027-01-15"))
    resolved = db.get_project(db.resolve_position(1))
    expect(resolved["due_date"] == "2027-01-15", "guided /due set the date")
    expect(db.get_state(PRIVATE_CHAT, USER["id"]) is None, "due flow state cleared")

    print("5. Report in group")
    await handlers.handle_update(
        _msg("/report", chat_id=GROUP_CHAT, chat_type="group")
    )
    expect("Status Report" in last(), "report renders in group")
    expect("Website Redesign" in last(), "report lists project")

    print("6. Mutating command blocked in group")
    await handlers.handle_update(
        _msg("/new", chat_id=GROUP_CHAT, chat_type="group")
    )
    expect("private chat" in last().lower(), "new blocked in group")

    print("7. Complete a project (by position #1) -> logs to GitHub")
    # Before any completion, positions equal ids, so #1 is the first project.
    expect(db.resolve_position(1) == pid, "position 1 maps to the first project")
    await handlers.handle_update(_msg("/complete 1"))
    expect(len(LOGGED) == 1, "completion logged to GitHub")
    expect(LOGGED[0]["project"]["id"] == pid, "correct project logged")
    expect(db.get_project(pid)["status"] == "Completed", "status Completed")
    expect(db.get_project(pid)["completed_at"] is not None, "completed_at set")
    # Completed projects drop out of the ongoing report.
    ongoing = db.list_projects(include_completed=False)
    expect(all(p["id"] != pid for p in ongoing), "completed removed from ongoing")

    print("8. Numbers shift up after a completion")
    expect(db.resolve_position(1) == pid2, "position 1 now maps to the next project")
    expect(db.position_of(pid2) == 1, "remaining project shifted up to #1")

    print("9. Cancel mid-flow")
    await handlers.handle_update(_msg("/update"))
    expect("number" in last().lower(), "update asks to pick a number")
    await handlers.handle_update(_msg("/cancel"))
    expect("cancelled" in last().lower(), "cancel works")
    expect(db.get_state(PRIVATE_CHAT, USER["id"]) is None, "state cleared")

    print("10. /project detail by position")
    await handlers.handle_update(_msg("/project 1"))
    expect("#1" in last(), "project detail shows position #1")
    expect("API Migration" in last(), "position 1 resolves to the shifted-up project")

    print("11. Unknown project number handled")
    await handlers.handle_update(_msg("/project 9999"))
    expect("No project" in last(), "missing project number handled")

    print("\nAll smoke tests passed ✅")


if __name__ == "__main__":
    try:
        asyncio.run(run())
    finally:
        os.unlink(_tmpdb.name)

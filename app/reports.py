"""Formatting helpers that turn project rows into Telegram HTML messages."""
from __future__ import annotations

import datetime as dt
import html
from typing import Any

from .db import ONGOING_STATUSES

STATUS_EMOJI = {
    "Not Started": "⚪️",
    "In Progress": "🔵",
    "Blocked": "🔴",
    "On Hold": "🟡",
    "Completed": "🟢",
}

PRIORITY_EMOJI = {
    "high": "🔺",
    "medium": "🔸",
    "low": "🔹",
}


def esc(value: Any) -> str:
    return html.escape(str(value if value is not None else ""))


def _num(p: dict[str, Any]) -> Any:
    """The user-facing number: a position (`no`) when annotated, else the id."""
    return p.get("no", p["id"])


def _priority_tag(priority: str) -> str:
    key = (priority or "").strip().lower()
    if key in PRIORITY_EMOJI:
        return f" {PRIORITY_EMOJI[key]}{esc(priority.capitalize())}"
    return ""


def project_line(p: dict[str, Any]) -> str:
    """One compact line for list/report views."""
    emoji = STATUS_EMOJI.get(p["status"], "•")
    parts = [f"{emoji} <b>#{_num(p)}</b> {esc(p['name'])}"]
    meta: list[str] = []
    if p.get("owner"):
        meta.append(f"👤 {esc(p['owner'])}")
    if p.get("due_date"):
        meta.append(f"📅 {esc(p['due_date'])}")
    prio = _priority_tag(p.get("priority", ""))
    if prio:
        meta.append(prio.strip())
    line = parts[0]
    if meta:
        line += "\n   " + " · ".join(meta)
    return line


def project_detail(p: dict[str, Any]) -> str:
    emoji = STATUS_EMOJI.get(p["status"], "•")
    lines = [
        f"{emoji} <b>#{_num(p)} · {esc(p['name'])}</b>",
        f"Status: <b>{esc(p['status'])}</b>",
    ]
    note = (p.get("latest_note") or "").strip()
    if note:
        lines.append(f"📝 <i>{esc(note)}</i>")
    if p.get("owner"):
        lines.append(f"Owner: {esc(p['owner'])}")
    if p.get("priority"):
        lines.append(f"Priority: {esc(p['priority'].capitalize())}")
    if p.get("due_date"):
        lines.append(f"Due: {esc(p['due_date'])}")
    if p.get("description"):
        lines.append(f"\n{esc(p['description'])}")
    created = p.get("created_at")
    if created:
        when = dt.datetime.utcfromtimestamp(int(created)).strftime("%Y-%m-%d")
        by = p.get("created_by_name") or "?"
        lines.append(f"\n<i>Created {when} by {esc(by)}</i>")
    return "\n".join(lines)


def build_report(
    projects: list[dict[str, Any]], *, title: str = "Project Status Report"
) -> str:
    """Group ongoing projects by status into a readable report."""
    ongoing = [p for p in projects if p["status"] != "Completed"]
    when = dt.datetime.utcnow().strftime("%Y-%m-%d %H:%M UTC")
    header = f"📊 <b>{esc(title)}</b>\n<i>{when}</i>\n"

    if not ongoing:
        return header + "\n✅ No ongoing projects. All clear!"

    # Count summary.
    counts = {s: 0 for s in ONGOING_STATUSES}
    for p in ongoing:
        counts[p["status"]] = counts.get(p["status"], 0) + 1
    summary_bits = [
        f"{STATUS_EMOJI[s]} {counts[s]} {s}"
        for s in ONGOING_STATUSES
        if counts.get(s)
    ]
    summary = "  ".join(summary_bits)

    sections: list[str] = [header, f"{summary}\n"]
    for status in ONGOING_STATUSES:
        group = [p for p in ongoing if p["status"] == status]
        if not group:
            continue
        sections.append(
            f"\n{STATUS_EMOJI[status]} <b>{esc(status)}</b> ({len(group)})"
        )
        for p in group:
            line = f"  <b>#{_num(p)}</b> {esc(p['name'])}"
            extra: list[str] = []
            if p.get("owner"):
                extra.append(f"👤 {esc(p['owner'])}")
            if p.get("due_date"):
                extra.append(f"📅 {esc(p['due_date'])}")
            if extra:
                line += " — " + " · ".join(extra)
            sections.append(line)

    sections.append(f"\n<i>Total ongoing: {len(ongoing)}</i>")
    return "\n".join(sections)

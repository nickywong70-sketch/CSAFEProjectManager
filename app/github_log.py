"""Append completed projects to a log file in a GitHub repository.

Uses the GitHub Contents API: read the current file (to get its blob SHA),
append a new markdown table row, and PUT the updated content back as a commit.
If the file does not exist yet, it is created with a header.
"""
from __future__ import annotations

import base64
import datetime as dt
from typing import Any, Optional

import httpx

from .config import get_config

_HEADER = (
    "# Completed Projects Log\n\n"
    "Automatically maintained by the Telegram project bot.\n\n"
    "| Completed (UTC) | ID | Project | Owner | Priority | Due | "
    "Description | Completed by |\n"
    "|---|---|---|---|---|---|---|---|\n"
)


def _cell(value: Any) -> str:
    """Escape a value for use inside a markdown table cell."""
    text = str(value or "").strip()
    if not text:
        return "—"
    # Escape pipes and collapse newlines so we never break the table.
    return text.replace("|", "\\|").replace("\n", " ").replace("\r", " ")


def _row(project: dict[str, Any], completed_by: str) -> str:
    completed_at = project.get("completed_at")
    when = (
        dt.datetime.utcfromtimestamp(int(completed_at)).strftime(
            "%Y-%m-%d %H:%M"
        )
        if completed_at
        else dt.datetime.utcnow().strftime("%Y-%m-%d %H:%M")
    )
    return (
        f"| {when} "
        f"| {_cell(project.get('id'))} "
        f"| {_cell(project.get('name'))} "
        f"| {_cell(project.get('owner'))} "
        f"| {_cell(project.get('priority'))} "
        f"| {_cell(project.get('due_date'))} "
        f"| {_cell(project.get('description'))} "
        f"| {_cell(completed_by)} |\n"
    )


class GitHubLogError(RuntimeError):
    pass


async def append_completed(
    project: dict[str, Any], completed_by: str
) -> Optional[str]:
    """Append the completed project to the GitHub log. Returns the commit URL,
    or None if GitHub integration is not configured.

    Raises GitHubLogError on API failure so the caller can surface it.
    """
    cfg = get_config()
    if not cfg.github_enabled:
        return None

    owner_repo = cfg.GITHUB_REPO
    path = cfg.GITHUB_LOG_PATH
    branch = cfg.GITHUB_BRANCH
    api = f"{cfg.GITHUB_API_BASE}/repos/{owner_repo}/contents/{path}"
    headers = {
        "Authorization": f"Bearer {cfg.GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "telegram-project-bot",
    }

    async with httpx.AsyncClient(timeout=25) as client:
        # 1. Fetch existing file (if any) to obtain its SHA and content.
        get_resp = await client.get(
            api, headers=headers, params={"ref": branch}
        )
        existing_sha: Optional[str] = None
        if get_resp.status_code == 200:
            body = get_resp.json()
            existing_sha = body.get("sha")
            current = base64.b64decode(body.get("content", "")).decode(
                "utf-8", errors="replace"
            )
            if not current.strip():
                current = _HEADER
            new_content = current
            if not new_content.endswith("\n"):
                new_content += "\n"
            new_content += _row(project, completed_by)
        elif get_resp.status_code == 404:
            new_content = _HEADER + _row(project, completed_by)
        else:
            raise GitHubLogError(
                f"GitHub GET failed ({get_resp.status_code}): {get_resp.text}"
            )

        # 2. Commit the updated content.
        put_payload: dict[str, Any] = {
            "message": (
                f"Log completed project #{project.get('id')}: "
                f"{project.get('name')}"
            ),
            "content": base64.b64encode(
                new_content.encode("utf-8")
            ).decode("ascii"),
            "branch": branch,
        }
        if existing_sha:
            put_payload["sha"] = existing_sha

        put_resp = await client.put(api, headers=headers, json=put_payload)
        if put_resp.status_code not in (200, 201):
            raise GitHubLogError(
                f"GitHub PUT failed ({put_resp.status_code}): {put_resp.text}"
            )
        data = put_resp.json()
        return data.get("commit", {}).get("html_url")

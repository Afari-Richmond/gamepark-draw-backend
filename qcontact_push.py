"""
Pushes the latest Game Park draw results into a Qcontact Knowledgebase
Article's chat_content field, so the AI Model's existing knowledge-base
search surfaces it automatically - no AI Function, no outbound call from
inside Qcontact needed (those are blocked in this environment).

Auth: Qcontact's devise_token_auth scheme. Sign in once with email/password
to get access-token/client/uid, then reuse those headers until they expire,
re-signing in automatically on a 401.
"""

from __future__ import annotations

import os
import threading

import requests

QCONTACT_BASE_URL = os.environ.get("QCONTACT_BASE_URL", "https://gamepark.qcontact.com")
QCONTACT_EMAIL = os.environ.get("QCONTACT_EMAIL", "")
QCONTACT_PASSWORD = os.environ.get("QCONTACT_PASSWORD", "")
QCONTACT_KB_ARTICLE_ID = os.environ.get("QCONTACT_KB_ARTICLE_ID", "")

_lock = threading.Lock()
_auth_headers: dict | None = None


def _sign_in() -> dict:
    resp = requests.post(
        f"{QCONTACT_BASE_URL}/api/v2/auth/sign_in",
        json={"email": QCONTACT_EMAIL, "password": QCONTACT_PASSWORD},
        timeout=15,
    )
    resp.raise_for_status()
    headers = {
        "access-token": resp.headers["access-token"],
        "client": resp.headers["client"],
        "uid": resp.headers["uid"],
    }
    return headers


def _get_auth_headers(force_refresh: bool = False) -> dict:
    global _auth_headers
    with _lock:
        if _auth_headers is None or force_refresh:
            _auth_headers = _sign_in()
        return _auth_headers


def update_kb_article(text: str) -> None:
    """PATCHes the configured KB article's chat_content with the given text.
    Re-authenticates once and retries if the cached session has expired."""
    if not (QCONTACT_EMAIL and QCONTACT_PASSWORD and QCONTACT_KB_ARTICLE_ID):
        raise RuntimeError(
            "QCONTACT_EMAIL, QCONTACT_PASSWORD and QCONTACT_KB_ARTICLE_ID must all be set"
        )

    url = f"{QCONTACT_BASE_URL}/api/v2/entities/KnowledgeBaseArticle/{QCONTACT_KB_ARTICLE_ID}"
    body = {"fields": {"chat_content": text}}

    headers = _get_auth_headers()
    resp = requests.patch(url, json=body, headers=headers, timeout=15)
    if resp.status_code == 401:
        headers = _get_auth_headers(force_refresh=True)
        resp = requests.patch(url, json=body, headers=headers, timeout=15)
    resp.raise_for_status()


def format_draw_results_text(snapshot: dict) -> str:
    """Builds a readable summary of the latest draw per game from the
    gamepark_api snapshot structure (see gamepark_api.build_snapshot)."""
    lines = ["Game Park draw results (auto-updated periodically):", ""]
    latest = snapshot.get("latest", {})
    for game in ("PICK4", "PICK1"):
        draw = latest.get(game)
        if not draw:
            continue
        nums = ", ".join(str(n) for n in draw["numbers"])
        gold = f" (Gold Ball: {draw['gold_ball']})" if draw.get("gold_ball") else ""
        lines.append(
            f"- {draw['game']}: latest draw was on {draw['date']} "
            f"({draw['time_slot']} slot, draw #{draw['draw_number']}) "
            f"with numbers {nums}{gold}."
        )
    lines.append("")
    lines.append(
        "If a customer asks about a game/day/time not listed above, say you "
        "don't have that specific result confirmed and offer to get an agent "
        "to check, rather than guessing."
    )
    return "\n".join(lines)

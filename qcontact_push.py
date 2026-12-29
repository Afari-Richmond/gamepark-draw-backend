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
QCONTACT_DRAW_ENTITY_TYPE = os.environ.get("QCONTACT_DRAW_ENTITY_TYPE", "c__drawresultstaging")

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


def draw_lookup_key(draw: dict) -> str:
    return f"{draw['game']}|{draw['date']}|{draw['time_slot']}"


def _draw_fields(draw: dict) -> dict:
    return {
        "c__lookup_key": draw_lookup_key(draw),
        "c__game": draw["game"],
        "c__draw_date": draw["date"],
        "c__time_slot": draw["time_slot"],
        "c__draw_number": str(draw["draw_number"]),
        "c__numbers": ",".join(str(n) for n in draw["numbers"]),
        "c__gold_ball": draw.get("gold_ball") or "",
    }


def _request(method: str, url: str, **kwargs) -> requests.Response:
    headers = _get_auth_headers()
    resp = requests.request(method, url, headers=headers, timeout=15, **kwargs)
    if resp.status_code == 401:
        headers = _get_auth_headers(force_refresh=True)
        resp = requests.request(method, url, headers=headers, timeout=15, **kwargs)
    return resp


# Qcontact's public REST API has no list/search-by-field endpoint for custom
# entities (only get/patch/delete/create by numeric id), so there's no way to
# ask the API "does a record with this lookup_key already exist". Instead we
# remember the id we got back the first time we created each lookup_key, and
# reuse it on every later refresh. This only needs to survive for the life of
# one running process - a restart just means that cycle's already-pushed
# draws get recreated once under the same lookup_key rather than updated in
# place, which is harmless for this read-mostly staging record store.
_entity_id_cache: dict[str, int] = {}


def upsert_draw_entity(draw: dict) -> None:
    """Creates or updates one draw result in the Qcontact Draw Result entity,
    keyed by lookup_key (game|date|time_slot)."""
    base = f"{QCONTACT_BASE_URL}/api/v2/entities/{QCONTACT_DRAW_ENTITY_TYPE}"
    fields = _draw_fields(draw)
    lookup_key = fields["c__lookup_key"]

    entity_id = _entity_id_cache.get(lookup_key)
    if entity_id is not None:
        resp = _request("PATCH", f"{base}/{entity_id}", json={"fields": fields})
        resp.raise_for_status()
        return

    resp = _request("POST", base, json={"fields": fields})
    if resp.status_code == 422 and "has already been taken" in resp.text:
        # Created in a previous process lifetime (e.g. before a restart wiped
        # _entity_id_cache) - there's no search API to recover its id, so
        # just leave the existing record as-is rather than failing the push.
        return
    resp.raise_for_status()
    _entity_id_cache[lookup_key] = resp.json()["id"]


def upsert_draw_entities(snapshot: dict) -> None:
    """Upserts every draw currently in the snapshot's rolling cache window
    into the Draw Result entity. One draw's failure doesn't block the rest -
    the first error encountered (if any) is raised after the loop completes."""
    first_error: Exception | None = None
    for draw in snapshot.get("by_key", {}).values():
        try:
            upsert_draw_entity(draw)
        except Exception as exc:  # noqa: BLE001 - collect and keep going
            if first_error is None:
                first_error = exc
    if first_error is not None:
        raise first_error


_TIME_SLOT_RECENCY = ["NIGHT", "EVENING", "MID-AFTERNOON", "AFTERNOON", "MORNING"]


def format_draw_results_text(snapshot: dict, history_days: int = 3) -> str:
    """Builds a readable summary of the latest draw per game, plus a short
    recent history, from the gamepark_api snapshot structure (see
    gamepark_api.build_snapshot).

    The AI Model can only answer from this text - it has no way to make a
    live outbound call from inside Qcontact - so "what came out yesterday"
    needs its answer sitting here already, not just the single latest draw
    per game. history_days controls how many of the most recent calendar
    days get included; keep it small so the KB article stays short enough
    for the model to read reliably.
    """
    lines = ["Game Park draw results (auto-updated periodically):", ""]
    latest = snapshot.get("latest", {})
    by_key = snapshot.get("by_key", {})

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

    recent_dates = sorted({date for (_game, date, _slot) in by_key.keys()}, reverse=True)[:history_days]
    if recent_dates:
        lines.append("")
        lines.append(f"Recent draw history (last {len(recent_dates)} days, most recent day first):")
        time_order = {slot: i for i, slot in enumerate(_TIME_SLOT_RECENCY)}
        for date in recent_dates:
            day_draws = [draw for (_game, dt, _slot), draw in by_key.items() if dt == date]
            day_draws.sort(key=lambda d: (d["game"], time_order.get(d["time_slot"], 99)))
            lines.append(f"- {date}:")
            for draw in day_draws:
                nums = ", ".join(str(n) for n in draw["numbers"])
                gold = f" (Gold Ball: {draw['gold_ball']})" if draw.get("gold_ball") else ""
                lines.append(f"  - {draw['game']} {draw['time_slot']}: {nums}{gold}")

    lines.append("")
    lines.append(
        "If a customer asks about a game/day/time not listed above, say you "
        "don't have that specific result confirmed and offer to get an agent "
        "to check, rather than guessing."
    )
    return "\n".join(lines)

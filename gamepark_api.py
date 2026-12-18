"""
Client for Game Park's own public draw-results API - the same one that powers
the "Winning Numbers" page on gameparkgames.com. No authentication required.

Endpoint: https://consumer-api.gameparkgames.com/api/draw-result/
Params:   page, game (PICK1/PICK4), fromDate, toDate (YYYY-MM-DD)
Response: {"success": true, "result": {"drawDetails": [...], "pageInfo": {...}}}
"""

from __future__ import annotations

import datetime
import requests

API_URL = "https://consumer-api.gameparkgames.com/api/draw-result/"

GAMES = ["PICK1", "PICK4"]

GAME_ALIASES = {
    "pick1": "PICK1", "pick 1": "PICK1",
    "pick4": "PICK4", "pick 4": "PICK4",
}

# Maps natural time-of-day words to the API's drawName values.
TIME_ALIASES = {
    "9am": "MORNING", "9:00am": "MORNING", "morning": "MORNING",
    "12pm": "AFTERNOON", "12:00pm": "AFTERNOON", "noon": "AFTERNOON", "midday": "AFTERNOON",
    "3pm": "MID-AFTERNOON", "15:00": "MID-AFTERNOON", "afternoon": "MID-AFTERNOON",
    "6pm": "EVENING", "18:00": "EVENING", "evening": "EVENING",
    "9pm": "NIGHT", "21:00": "NIGHT", "night": "NIGHT",
}

TIME_SLOT_ORDER = ["MORNING", "AFTERNOON", "MID-AFTERNOON", "EVENING", "NIGHT"]

# Python's date.weekday(): Monday=0 .. Sunday=6
DAY_ALIASES = {
    "monday": 0, "mon": 0,
    "tuesday": 1, "tue": 1, "tues": 1,
    "wednesday": 2, "wed": 2,
    "thursday": 3, "thu": 3, "thurs": 3,
    "friday": 4, "fri": 4,
    "saturday": 5, "sat": 5,
    "sunday": 6, "sun": 6,
}


def normalize_game(value: str) -> str | None:
    return GAME_ALIASES.get(value.strip().lower())


def normalize_time(value: str) -> str | None:
    return TIME_ALIASES.get(value.strip().lower())


def normalize_day(value: str) -> int | None:
    return DAY_ALIASES.get(value.strip().lower())


def most_recent_date_for_weekday(weekday: int, today: datetime.date | None = None) -> str:
    """Returns the most recent date (today or earlier) matching the given weekday,
    as a YYYY-MM-DD string."""
    today = today or datetime.date.today()
    offset = (today.weekday() - weekday) % 7
    return (today - datetime.timedelta(days=offset)).isoformat()


def _normalize_draw(raw: dict) -> dict:
    return {
        "game": raw["game"],
        "date": raw["drawDate"],
        "time_slot": raw["drawName"],
        "draw_number": raw["drawNumber"],
        "numbers": raw["drawResult"] if isinstance(raw["drawResult"], list) else [raw["drawResult"]],
        "gold_ball": raw["drawMegaballColor"] if raw.get("isMegaball") == "Y" else None,
    }


def fetch_draws(game: str, from_date: str, to_date: str) -> list[dict]:
    """Fetches and normalizes all draws for a game within a date range (inclusive),
    following pagination automatically."""
    results: list[dict] = []
    page = 1
    while True:
        resp = requests.get(
            API_URL,
            params={"page": page, "game": game, "fromDate": from_date, "toDate": to_date},
            timeout=10,
        )
        resp.raise_for_status()
        data = resp.json()
        if not data.get("success"):
            raise RuntimeError(data.get("message", "Game Park API call failed"))
        result = data["result"]
        results.extend(_normalize_draw(d) for d in result["drawDetails"])
        page_info = result.get("pageInfo", {})
        if page_info.get("currentPage", page) >= page_info.get("totalPage", page):
            break
        page += 1
    return results


_history_cache: dict[tuple[str, str], list[dict]] = {}


def fetch_single_date(game: str, date: str) -> list[dict]:
    """Fetches (and caches in-process) all draws for one game on one exact date.
    Used for on-demand lookups of dates outside the rolling snapshot window -
    Game Park's own API retains history going back many months, so there's no
    need to pre-cache more than a short recent window ourselves."""
    key = (game, date)
    if key not in _history_cache:
        _history_cache[key] = fetch_draws(game, date, date)
    return _history_cache[key]


def build_snapshot(days_back: int = 10) -> dict:
    """Fetches recent draws for every game and returns a cache keyed by
    (game, date, time_slot), plus a 'latest' entry per game."""
    today = datetime.date.today()
    from_date = (today - datetime.timedelta(days=days_back)).isoformat()
    to_date = today.isoformat()

    snapshot: dict = {}
    latest: dict = {}
    for game in GAMES:
        draws = fetch_draws(game, from_date, to_date)
        for draw in draws:
            snapshot[(draw["game"], draw["date"], draw["time_slot"])] = draw
            current_latest = latest.get(game)
            if current_latest is None or (
                draw["date"], draw["draw_number"]
            ) > (current_latest["date"], current_latest["draw_number"]):
                latest[game] = draw
    return {"by_key": snapshot, "latest": latest}

"""
Game Park draw-results backend.

Serves the latest lottery draw numbers (Pick1 / Pick4), refreshed on a
schedule directly from Game Park's own public draw-results API - the same
one that powers the "Winning Numbers" page on gameparkgames.com. No file
upload, no OneDrive link, no auth needed.

ENDPOINTS:
  GET /health
  GET /draw?game=pick4&date=2026-12-15&time=morning
  GET /draw?game=pick4&day=sat&time=9pm        (resolves to the most recent matching date)
  GET /draw/day?date=2026-12-15                (all draws that day; omit game for both)
  GET /draw/day?day=sat&game=pick4             (all of one game's draws that day)
  GET /draw/latest                             (latest draw for both pick1 and pick4)
  GET /draw/latest?game=pick4                  (latest draw for one game)
  POST /refresh   (manual trigger, normally runs on a schedule)
"""

from __future__ import annotations

import os
import threading
import time as time_module
from typing import Optional

from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import FastAPI, HTTPException, Query

import gamepark_api
import qcontact_push

REFRESH_INTERVAL_MINUTES = int(os.environ.get("REFRESH_INTERVAL_MINUTES", "15"))
DAYS_BACK = int(os.environ.get("DAYS_BACK", "10"))

app = FastAPI(title="Game Park Draw Results API")

_lock = threading.Lock()
_snapshot: dict = {}
_last_refreshed: float | None = None
_last_error: str | None = None
_last_qcontact_push_error: str | None = None


def refresh():
    global _snapshot, _last_refreshed, _last_error, _last_qcontact_push_error
    try:
        snapshot = gamepark_api.build_snapshot(days_back=DAYS_BACK)
        with _lock:
            _snapshot = snapshot
            _last_refreshed = time_module.time()
            _last_error = None
    except Exception as exc:  # keep serving stale data rather than crash
        with _lock:
            _last_error = str(exc)
        return

    try:
        text = qcontact_push.format_draw_results_text(snapshot)
        qcontact_push.update_kb_article(text)
        qcontact_push.upsert_draw_entities(snapshot)
        with _lock:
            _last_qcontact_push_error = None
    except Exception as exc:  # KB/entity push failing shouldn't take the API down
        with _lock:
            _last_qcontact_push_error = str(exc)


scheduler = BackgroundScheduler()
scheduler.add_job(refresh, "interval", minutes=REFRESH_INTERVAL_MINUTES, id="refresh")


@app.on_event("startup")
def _startup():
    refresh()  # populate cache immediately on boot
    scheduler.start()


@app.get("/health")
def health():
    with _lock:
        return {
            "status": "ok" if _last_refreshed else "not_yet_refreshed",
            "last_refreshed_unix": _last_refreshed,
            "last_error": _last_error,
            "cached_draws": len(_snapshot.get("by_key", {})),
            "last_qcontact_push_error": _last_qcontact_push_error,
        }


@app.post("/refresh")
def manual_refresh():
    refresh()
    with _lock:
        if _last_error:
            raise HTTPException(status_code=502, detail=_last_error)
        return {"refreshed": True, "cached_draws": len(_snapshot.get("by_key", {}))}


@app.get("/draw")
def get_draw(
    game: str = Query(..., description="pick1 or pick4"),
    time: str = Query(..., description="draw time, e.g. morning, noon, afternoon, evening, night, or 9am/12pm/3pm/6pm/9pm"),
    date: Optional[str] = Query(None, description="YYYY-MM-DD; use this or day, not both"),
    day: Optional[str] = Query(None, description="day of the week, e.g. saturday or sat"),
):
    g = gamepark_api.normalize_game(game)
    if not g:
        raise HTTPException(status_code=400, detail=f"Unknown game '{game}'. Expected pick1 or pick4.")
    t = gamepark_api.normalize_time(time)
    if not t:
        raise HTTPException(status_code=400, detail=f"Unknown time '{time}'.")

    if date:
        target_date = date
    elif day:
        weekday = gamepark_api.normalize_day(day)
        if weekday is None:
            raise HTTPException(status_code=400, detail=f"Unknown day '{day}'.")
        target_date = gamepark_api.most_recent_date_for_weekday(weekday)
    else:
        raise HTTPException(status_code=400, detail="Provide either 'date' or 'day'.")

    with _lock:
        draw = _snapshot.get("by_key", {}).get((g, target_date, t))
    if not draw:
        # Outside the rolling cache window - fetch that exact date live from
        # Game Park's own API, which retains history going back many months.
        try:
            draws = gamepark_api.fetch_single_date(g, target_date)
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc))
        draw = next((d for d in draws if d["time_slot"] == t), None)
        if draw:
            try:
                qcontact_push.upsert_draw_entity(draw)
            except Exception:
                pass  # best-effort; don't fail the lookup over a push error
    if not draw:
        raise HTTPException(status_code=404, detail="No draw data found for that game/date/time.")
    return draw


@app.get("/draw/day")
def get_draw_day(
    game: Optional[str] = Query(None, description="pick1 or pick4; omit for both games"),
    date: Optional[str] = Query(None, description="YYYY-MM-DD; use this or day, not both"),
    day: Optional[str] = Query(None, description="day of the week, e.g. saturday or sat"),
):
    if date:
        target_date = date
    elif day:
        weekday = gamepark_api.normalize_day(day)
        if weekday is None:
            raise HTTPException(status_code=400, detail=f"Unknown day '{day}'.")
        target_date = gamepark_api.most_recent_date_for_weekday(weekday)
    else:
        raise HTTPException(status_code=400, detail="Provide either 'date' or 'day'.")

    if game:
        g = gamepark_api.normalize_game(game)
        if not g:
            raise HTTPException(status_code=400, detail=f"Unknown game '{game}'. Expected pick1 or pick4.")
        games_to_fetch = [g]
    else:
        games_to_fetch = gamepark_api.GAMES

    draws = []
    for g in games_to_fetch:
        with _lock:
            cached = [
                d for (gm, dt, _t), d in _snapshot.get("by_key", {}).items()
                if gm == g and dt == target_date
            ]
        if cached:
            draws.extend(cached)
        else:
            try:
                fetched = gamepark_api.fetch_single_date(g, target_date)
            except Exception as exc:
                raise HTTPException(status_code=502, detail=str(exc))
            for d in fetched:
                try:
                    qcontact_push.upsert_draw_entity(d)
                except Exception:
                    pass
            draws.extend(fetched)

    if not draws:
        raise HTTPException(status_code=404, detail="No draw data found for that date.")

    def sort_key(d):
        order = gamepark_api.TIME_SLOT_ORDER
        return (d["game"], order.index(d["time_slot"]) if d["time_slot"] in order else 99)

    draws.sort(key=sort_key)
    return {"date": target_date, "draws": draws}


@app.get("/draw/latest")
def get_latest(game: Optional[str] = Query(None, description="pick1 or pick4; omit for both games")):
    if game:
        g = gamepark_api.normalize_game(game)
        if not g:
            raise HTTPException(status_code=400, detail=f"Unknown game '{game}'. Expected pick1 or pick4.")
        with _lock:
            draw = _snapshot.get("latest", {}).get(g)
        if not draw:
            raise HTTPException(status_code=404, detail="No draw data cached yet.")
        return draw

    with _lock:
        latest = dict(_snapshot.get("latest", {}))
    if not latest:
        raise HTTPException(status_code=404, detail="No draw data cached yet.")
    return {"latest": latest}

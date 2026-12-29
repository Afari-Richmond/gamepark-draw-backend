# Game Park Draw Results Backend

Serves the latest Pick1 / Pick4 lottery draw numbers so the Qcontact chatbot
can answer "what came out this morning/afternoon/etc." questions.

## How it works

1. On startup, and then every `REFRESH_INTERVAL_MINUTES` (default 15), the
   service calls Game Park's own public draw-results API - the same one
   that powers the "Winning Numbers" page on gameparkgames.com - and caches
   the last `DAYS_BACK` days (default 10) of draws in memory.
2. The chatbot calls this API with clean parameters and gets back the
   numbers drawn.

No file upload, no OneDrive link, no authentication - this reads directly
from `https://consumer-api.gameparkgames.com/api/draw-result/`, which is
unauthenticated and public (it's what the website itself calls).

## Endpoints

- `GET /health` - status, last refresh time, how many draws are cached.
- `GET /draw?game=pick4&time=morning&day=saturday` - resolves `day` to the
  most recent matching date (today or earlier) and returns that draw.
- `GET /draw?game=pick4&time=morning&date=2026-12-15` - draw on an exact date.
  Provide either `day` or `date`, not both.
- `GET /draw/latest?game=pick4` - most recent draw for a game, regardless of
  date/time (use this when the customer doesn't specify a day/time).
- `POST /refresh` - manually force a re-fetch (normally not needed, runs on
  its own schedule).

`game` accepts `pick1`/`pick4` (with or without a space). `day` accepts full
or short weekday names (`saturday`, `sat`). `time` accepts
`9am/12pm/3pm/6pm/9pm` or the words `morning/noon/afternoon/evening/night`
(mapped to the API's own `MORNING/AFTERNOON/MID-AFTERNOON/EVENING/NIGHT`
draw slots).

Response shape:

```json
{"game":"PICK4","date":"2026-12-15","time_slot":"MORNING","draw_number":4249,"numbers":[5,9,9,5],"gold_ball":null}
```

`gold_ball` is `"GOLD"` or `"WHITE"` for Pick1's bonus-ball draws, `null`
for Pick4 (which has no bonus ball).

## Run locally

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
uvicorn app:app --host 0.0.0.0 --port 8000
```

## Deploy (Render.com - free tier, ~5 minutes)

1. Push this folder to a GitHub repo.
2. In Render: New -> Blueprint -> pick the repo (it will read `render.yaml`
   automatically), or New -> Web Service with:
   - Build command: `pip install -r requirements.txt`
   - Start command: `uvicorn app:app --host 0.0.0.0 --port $PORT`
3. No other setup needed - the public API requires no credentials.

## Wiring into the Qcontact AI Model

Qcontact's AI Functions run in a sandbox that cannot make outbound HTTP
calls to external domains (confirmed by testing - the request never reaches
this server's logs, and the call fails with no catchable error, even inside
a try/catch). So instead of the AI calling this API live during a chat, this
service pushes results the other way:

On every refresh cycle, after updating its own cache, the service also signs
in to Qcontact and PATCHes a Knowledgebase Article's `chat_content` field
with a plain-text summary of the latest draws, plus a short recent-history
section (last 3 calendar days per game, see `format_draw_results_text` in
`qcontact_push.py`). The history section exists because the AI Model has no
way to make a live call back into this service during a chat - anything it
needs to answer "what came out yesterday"-style questions has to already be
sitting in this text. The Game Park AI Model's existing knowledge-base
search picks the article up automatically, the same way it finds any other
KB article - no Function, no Entity, no Workflow needed on Qcontact's side.

### Required environment variables (set in Render's dashboard, not in code)

- `QCONTACT_BASE_URL` - e.g. `https://gamepark.qcontact.com`
- `QCONTACT_EMAIL` / `QCONTACT_PASSWORD` - login for a Qcontact user that can
  edit Knowledgebase Articles. Ideally a dedicated API/service user rather
  than a real person's login.
- `QCONTACT_KB_ARTICLE_ID` - the ID of the "Game Park - Latest Draw Results"
  article (already created: `41220039158`, Brand = Help Centre).

If these aren't set, or the push fails for any reason, `/health` reports it
under `last_qcontact_push_error` - the rest of the API keeps working
regardless, since the push failure is caught separately from the draw-data
refresh.

### On the Qcontact side

Nothing else needed - the AI Model's system prompt should simply be told it
can find current draw results in the knowledge base (and to defer to an
agent if the specific game/day/time asked about isn't covered).

# Branch Executive Secretary Tool

A simple, secure website for tracking:
- Sacrament meeting talks (speaker + topic + date)
- A calendar view of talks and interviews
- Interview scheduling
- Temple recommend expiration dates and Protecting Children & Youth training due dates (manual entry)
- Stream program export for OBS automation

## Quick start (local)

1. Open a terminal in this folder.
2. Create a virtual environment and install dependencies:

```bash
python -m venv .venv
.venv\\Scripts\\activate
pip install -r requirements.txt
```

3. Create a `.env` file based on `.env.example`.
4. Run the app:

```bash
python run.py
```

Then open `http://127.0.0.1:5000`.

## Install on Android

The site is a progressive web app. In Chrome on a phone, open the site, then use the Chrome menu and choose **Install app** or **Add to Home screen**. The home-screen icon is named Branch Secretary and opens full screen, without the browser address bar.

Schedules and member records are always loaded from the server. The installed app does not keep a copy of that data on the phone. If the phone is offline, a short offline page is shown instead.

## Stream API (OBS)

Machine-readable sacrament program for a given Sunday. Uses a dedicated API key
(not a human login), so a local OBS controller can pull speakers and hymns safely.

### Setup

1. Generate a long random key, for example:

```bash
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

2. Set `STREAM_API_KEY` in `.env` (local) or in the Render environment variables (production).
3. Redeploy / restart the app.

If `STREAM_API_KEY` is unset, the endpoint returns **503** and stays disabled.

### Endpoint

```http
GET /api/stream/program?date=YYYY-MM-DD
```

`date` is optional. When omitted, the next/current sacrament Sunday is used
(same rule as the bulletin builder).

### Auth (header only)

```http
Authorization: Bearer <STREAM_API_KEY>
```

```http
X-Stream-Api-Key: <STREAM_API_KEY>
```

The key is not accepted in the query string. `date` may still be a query parameter.

### Example

```bash
curl -sS -H "Authorization: Bearer $STREAM_API_KEY" \
  "https://branch-secretary-tool.onrender.com/api/stream/program?date=2026-07-12"
```

### Response shape (schema_version 1)

```json
{
  "schema_version": 1,
  "date": "2026-07-12",
  "date_display": "July 12, 2026",
  "meeting": {
    "type": "sacrament",
    "speakers_mode": "talks",
    "is_special": false,
    "presiding": "...",
    "conducting": "...",
    "sacrament_notes": "..."
  },
  "hymns": {
    "opening": { "number": "6", "title": "...", "line": "#6  ...", "lyrics": null, "has_lyrics": false },
    "sacrament": { "...": "..." },
    "intermediate": null,
    "closing": { "...": "..." }
  },
  "speakers": [
    { "index": 1, "order": 1, "name": "Jane Doe", "calling": null, "topic": "Faith" }
  ],
  "stream_cues": [
    { "id": "opening_hymn", "label": "Opening hymn: ...", "scene_hint": "hymn" },
    { "id": "sacrament", "label": "Sacrament (pause live feed)", "scene_hint": "sacrament" },
    { "id": "speaker_1", "label": "Speaker 1: Jane Doe", "scene_hint": "speaker" },
    { "id": "intermission", "scene_hint": "intermission" },
    { "id": "sunday_school", "scene_hint": "sunday_school" }
  ],
  "bulletin_saved": true,
  "generated_at": "2026-07-12T14:00:00Z"
}
```

Data comes from the **bulletin draft** for that date (if saved), otherwise branch
bulletin defaults, plus **talks** assigned to that Sunday. Adult hymn **lyrics**
are only present when available in the app’s lyrics data (Children’s Songbook is
populated today; Hymns titles always resolve from `data/hymns.json`).

`calling` is reserved for a future field and is currently always `null`.

## Hosting

Render starts the app with `gunicorn --bind 0.0.0.0:$PORT run:app` and its own `DATABASE_URL`. On Render, the existing `SECRET_KEY` still signs sessions. The published Grok Build app requires `SESSION_SECRET` and refuses requests when it is missing.

Grok Build runs `wsgi.py` and gives the app a separate Postgres database. The live rows stay in whatever database Render's `DATABASE_URL` points at (this account has no Render Postgres and the web service has no disk). To bring them over, set `SOURCE_DATABASE_URL` to that same connection string. On startup, if the new database has no users, the app copies every table once. Existing sign-in passwords keep working because the password hashes are copied. Then remove `SOURCE_DATABASE_URL`. If the copy cannot reach the source, the new database is left empty so the next start can try again.

`STREAM_API_KEY` is optional. When it is unset, `GET /api/stream/program` stays disabled. The same header also authorizes `POST /api/admin/import`, which loads a JSON table export into an empty database. That endpoint does not read files from the repository.

## Notes about Church data

This app does **not** connect to Church membership systems (LCR / Church Account data). Those systems contain sensitive records and generally do not provide an approved public API for custom apps. This tool is designed for **manual entry** or **importing a CSV you are authorized to export**.

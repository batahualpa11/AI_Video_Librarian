# nyp-video-librarian-ui

User interface for the NYP Video Librarian — a Vue 3 + Vuetify single-page app for
browsing archival video content, backed by the FastAPI service in
[`nyp-video-librarian-api-service`](../nyp-video-librarian-api-service).

## Features

- **Library browse & search** — responsive card grid of every video in the archive,
  with free-text search (file name or folder), format filter (MP4/MOV/MXF/…), and
  sorting by name, newest first, or folder path.
- **Video detail & playback** — per-video page with an HTML5 player, archive metadata
  (file name, folder, format), and an on-demand file-size lookup that goes through the
  API's SQS request/reply pipeline. Detail pages are deep-linkable
  (`/video/:id`, where `id` is a URL-safe base64 encoding of the archive path).
- **Archive operations** — app bar shows live API health (`GET /healthz`) and a
  **Run backup** button that publishes a backup request (`POST /backup`) after a
  confirmation dialog.
- **Sample-data (mock) mode** — with `VITE_USE_MOCK=true` the whole UI runs against
  built-in sample archive data (with freely licensed sample streams so playback works),
  which is useful while the backend listing pipeline is still being finished. A
  "Sample data" chip in the app bar makes the mode visible.

## Tech stack

| Layer | Choice |
| --- | --- |
| Framework | Vue 3 (`<script setup>` composition API) |
| Components | Vuetify 3 (Material Design, custom dark "archive" theme) |
| State | Pinia |
| Routing | vue-router 4 |
| Build tool | Vite 6 |

## Getting started

```bash
npm install
cp .env.example .env   # then adjust values as needed
npm run dev            # http://localhost:5173
```

Other scripts: `npm run build` (production bundle in `dist/`), `npm run preview`.

> The API service's CORS default only allows `http://localhost:5173`. If Vite falls
> back to another port (because 5173 is taken), either free the port or add the new
> origin to the API's `CORS_ALLOWED_ORIGINS`.

## Configuration (`.env`)

| Variable | Purpose | Default |
| --- | --- | --- |
| `VITE_API_BASE_URL` | Base URL of the FastAPI service | `http://localhost:8000` |
| `VITE_MEDIA_BASE_URL` | Base URL that serves the archived media files over HTTP (playback = `MEDIA_BASE_URL` + archive path). Leave unset to disable playback. | `http://localhost:8000/media` |
| `VITE_THUMBNAIL_BASE_URL` | Base URL that serves generated video thumbnails (thumbnail = `THUMBNAIL_BASE_URL` + `/` + the video's id + `.jpg`). Leave unset to show the placeholder icon instead. | unset |
| `VITE_ARCHIVE_ROOT` | Archive path sent to `POST /fs/ls` for the library listing | `/video_file_backup` |
| `VITE_USE_MOCK` | `true` = serve built-in sample data instead of calling the API | `true` |

## How it talks to the FastAPI service

All HTTP access lives in `src/api/client.js`; nothing else in the app knows about
endpoint shapes, so backend changes only ever touch that file.

| UI action | Endpoint | Body |
| --- | --- | --- |
| Health chip | `GET /healthz` | — |
| Run backup | `POST /backup` | — |
| Load library | `POST /fs/ls` | `{"attributes": {"command": "ls", "path": "<archive root>"}}` |
| Fetch file size | `POST /file_size` | `{"attributes": {"command": "file_size", "path": "<file path>"}}` |

The client tolerates every response shape the SQS pipeline can produce for listings:
a plain JSON array, a JSON-encoded string of an array, or the full
`{command: {attributes: {message: …}}}` SQS envelope (see `parseListing`).

## Project structure

```
src/
  main.js                  App bootstrap (Vue + Pinia + router + Vuetify)
  App.vue                  App shell: bar, health chip, backup dialog, snackbar
  plugins/vuetify.js       Vuetify setup + dark "archiveDark" theme
  router/index.js          Routes: / (library) and /video/:id (detail)
  api/
    client.js              FastAPI client + response parsing + mock switch
    mock.js                Sample archive data & streams for VITE_USE_MOCK=true
  stores/library.js        Pinia store: listing, search/filter/sort, size cache
  utils/video.js           Path→entry parsing, video-extension filter, id codec,
                           byte formatting
  views/
    LibraryView.vue        Browse/search grid
    VideoDetailView.vue    Player + metadata + size lookup
  components/
    VideoCard.vue          Library grid card
```

## Changelog

### 2026-07-08 — Initial UI build

- Scaffolded the project: Vite 6 + Vue 3 + Vuetify 3 + Pinia + vue-router, with a
  custom dark theme, `.env`-driven configuration, and `.gitignore`.
- Built the API client (`src/api/client.js`) matching the real
  `nyp-video-librarian-api-service` endpoints (`/healthz`, `/backup`, `/fs/ls`,
  `/file_size`), including tolerant parsing of SQS-wrapped replies and surfacing of
  the API's `{"error": …}`-inside-200 failure style.
- Added mock mode (`src/api/mock.js`) with 25 sample archive entries and working
  sample streams (the old `gtv-videos-bucket` Google sample URLs now return 403, so
  W3C/Blender-hosted samples are used).
- Built the library view (search, format filter, sort, refresh, empty/error states),
  the video detail view (HTML5 player with graceful no-media fallback, metadata
  table, size fetch through `/file_size`), and the app shell (health chip, backup
  trigger with confirmation and result snackbar).
- Verified end-to-end in dev: production build passes, library grid and detail
  playback confirmed in a real browser.

## Backend status (2026-07-16)

The full round trip now works end-to-end with `VITE_USE_MOCK=false`:

- **`POST /backup`** — the api-service publishes an `action="backup"` message with
  a `CorrelationId` and waits for the backup service's acknowledgement. The backup
  service's new `src/backup.py` starts the backup command (`BACKUP_CMD` env var,
  defaulting to the daily rclone copy) in a background thread, acks immediately,
  and publishes a `backup-status` message when the run finishes.
- **`POST /fs/ls` and `POST /file_size`** — both use CorrelationId request/reply:
  the api-service registers the id, publishes, and its listener thread resolves the
  pending HTTP request when the backup service echoes the id back (which
  `backup-service/src/main.py` does via `post_message`). Timeout is
  `SQS_REPLY_TIMEOUT_SECONDS` (default 30s).
- **CORS** — the api-service allows `http://localhost:5173` by default; override
  with `CORS_ALLOW_ORIGINS` (comma-separated).

Media and thumbnails, resolved (2026-07-29):

- **Media/thumbnail serving does *not* live in api-service.** The earlier idea here
  (mount the archive volume in api-service and add `app.mount("/media", StaticFiles(...))`)
  doesn't work: api-service deploys to ECS, a separate host with no access to the
  archive host's LucidLink FUSE mount. Instead, `nyp-video-librarian-backup-service`
  now runs nginx directly on its EC2 instance, serving `/media/` from the LucidLink
  mount and `/thumbnails/` from a generated-thumbnail cache dir. Point
  `VITE_MEDIA_BASE_URL` / `VITE_THUMBNAIL_BASE_URL` at that instance (see that repo's
  README, "Media & Thumbnails" section) rather than at api-service.
- **Thumbnails** are generated server-side by `backup-service/src/fs.py` (ffmpeg,
  one frame per video, cached to disk, generated once during the existing background
  `ls` walk) and consumed here via `VITE_THUMBNAIL_BASE_URL` in `src/utils/video.js`
  and rendered in `src/components/VideoCard.vue` (falls back to the placeholder icon
  if the URL is unset or the image 404s/errors).

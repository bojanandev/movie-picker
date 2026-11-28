# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project

`movie-pick` is a personal learning project: a Python CLI and local web UI that recommends movies and TV shows using the Claude API, the user's ratings, their streaming subscriptions, and IMDb/Rotten Tomatoes scores. It is a personal project, so keep Valtech and client data out of it (code, tests, sample data).

## Commands (Windows / PowerShell)

```powershell
.\.venv\Scripts\python -m pip install -e ".[dev]"   # install (venv already at .venv)
.\.venv\Scripts\python -m pytest -q                 # all tests
.\.venv\Scripts\python -m pytest tests/test_store_cli.py::test_rating_roundtrip_and_update   # single test
.\.venv\Scripts\movie-pick <command>                # run the CLI (or: python -m movie_pick.cli)
```

No linter is configured yet.

Claude Code setup in `.claude/`: a PostToolUse hook (`settings.json` -> `hooks/pytest_after_edit.py`) runs pytest after every Edit/Write of a `.py`, `.html` or `.toml` file and reports failures back (exit code 2); the `new-feature` skill is the checklist for adding a feature.

## Architecture

- `src/movie_pick/cli.py`: argparse subcommands; `main(argv)` returns an exit code (2 on user errors) so tests call it directly.
- `src/movie_pick/store.py`: SQLite persistence in `movie-picker.db` (tables `ratings`, `watchlist`, `services`, `config`, `meta`; a `media` column for movie/tv) in a user data folder outside the repo: `%APPDATA%\movie-picker` on Windows, `~/.local/share/movie-picker` elsewhere. Each call opens its own connection and transaction. Set `MOVIE_PICK_DATA` to redirect it; tests do this with a `tmp_path` autouse fixture, so tests must never touch real data. One-time migration: when the database does not exist, the old JSON files are read from `json_dir()` (`MOVIE_PICK_JSON_DIR`, else the `MOVIE_PICK_DATA` folder, else the repo's `data/`), copied to `json-backup/` next to the database and imported; the DB is built in a temp file so a broken JSON file migrates nothing. JSON files are never changed. CLI `where` prints the DB path and migration info.

- `src/movie_pick/recommender.py` + `prompts.py`: `suggest()`/`similar()` ask an AI provider chosen by `MOVIE_PICK_PROVIDER` (`claude` default, `gemini`, or `both`) and parse the JSON reply, dropping already-rated titles. Claude: `client.beta.messages.create` with JSON-schema `output_config`, effort `low`, key `ANTHROPIC_API_KEY`, and the server-side refusal fallback (`fallbacks="default"`, beta `server-side-fallback-2026-07-01`): if the model declines, the API retries on a fallback model in the same call, so a `refusal` stop reason means the fallback declined too. Gemini: `google-genai` `generate_content` with `response_mime_type="application/json"` (shape given in the prompt, not a schema, so it works across SDK versions), key `GEMINI_API_KEY`, model from `MOVIE_PICK_GEMINI_MODEL` (default alias `gemini-flash-latest`, unverified; free-tier quota varies per model). Failures raise `RecommenderError` (the CLI prints them, exit code 2). Tests pass a fake `client`; no real API calls.
  Provider `both` (env, CLI `--ai claude|gemini|both`, web `ai` field / "AI model" picker saved in localStorage): asks Claude and Gemini in parallel (threads) and `merge()`s the lists (same normalized title, year within 1); titles both picked come first, the rest interleave by position. Each `Pick.sources` names the model(s); `_collect` also unions sources when two picks hit the same TMDB id. A provider without a key is skipped and one that fails is noted (`notes` list); only all-failing raises. In tests `client` may be `{"claude": ..., "gemini": ...}`.

- `src/movie_pick/config.py`: `app_dir()` (project root for a source checkout, else `~/.movie-pick`; holds `.env` and the old JSON `data/` folder) and the `.env` loader (override with `MOVIE_PICK_ENV_FILE`); never overrides real env vars and skips empty values. `cli.main` calls it first.
- `src/movie_pick/tmdb.py`: `TmdbClient.find_movie` (same title ignoring case/punctuation/leading "The", and year within 1, to reject hallucinated titles), `details` (one call returning flatrate providers for a country plus the IMDb id) and `check` (cheap auth probe; the pipeline calls it before the paid Claude call). Auth: `TMDB_READ_TOKEN` (Bearer) or `TMDB_API_KEY`.
- `src/movie_pick/pipeline.py`: three entry points sharing `_collect` (verify on TMDB, filter to subscriptions with loose name match, OMDb scores and thresholds, stop at `count`, notes about what was dropped; one round only). `run()` asks Claude for count x 3 candidates; `run_tmdb_similar()` uses TMDB's recommendations (no Claude, needs only TMDB/OMDb keys); `lookup()` reports where one title streams plus its scores. CLI `similar` defaults to TMDB (`--claude` switches); web kinds are `for_you` (default), `suggest` (Claude mood), `similar` (TMDB), `similar_claude`.
  "For you": `recommender.for_you` asks for titles from the ratings alone (no request; errors if there are none) via `prompts.FOR_YOU_TEMPLATE`; `pipeline.run("for_you", None, ...)` asks for count x 4 candidates. CLI: `suggest` with no request; web: the first, default Discover mode (text field hidden). `prompts.ratings_block` sends every rating up to 120 (`MAX_FULL`); above that only the 80 highest and 30 lowest rated (other media: full up to 40, else 25 + 10), for every AI kind. `_collect(rated=...)` drops picks whose TMDB or AI title matches a rated title (`run` passes the ratings), with a note.

- `src/movie_pick/web.py` + `templates/index.html`: local Flask UI (`movie-pick web [--port 5000]`, binds 127.0.0.1 only). JSON API under `/api/*` reuses `store` and `pipeline.run`; user-facing errors come from `pipeline.USER_ERRORS` (shared with the CLI) and map to HTTP 400. A `before_request` guard rejects foreign `Host` (DNS rebinding), foreign `Origin`, and non-JSON POST/DELETE; `/api/state` returns only booleans for keys. The page inserts all server text with `textContent`, never `innerHTML`. The page ("Cinema night" style, dark default with a light toggle saved in localStorage) has hash-routed tabs `#discover`, `#watchlist`, `#ratings`, `#settings` on one page; it only links to TMDB/YouTube and loads images from `image.tmdb.org`, each checked by a regex first.

- Watchlist: `store.py` keeps the `watchlist` table (returned as `[{title, year, tmdb_id?, media?}]`; `mark_watched` removes the entry and rates it, validating first). Marking watched always needs a rating: CLI `watchlist watched "Title" RATING`, web "✓ Watched" opens a half-star picker (`starPicker(onPick, sticky=true)`) whose "Save as watched" stays disabled until a value is picked; the API rejects a missing rating. Watchlisted titles are excluded from every suggestion path via the `exclude` argument of `pipeline._collect` (CLI and web pass the watchlist titles). `pipeline.watchlist_status` fetches streaming and scores on demand (CLI `watchlist list --check`, web "Check availability"), never on page load.

- Easier rating: quick rate = `TmdbClient.well_known(page)` (TMDB `/discover/{media}` sorted by vote count, poster and plot from the list call) -> `pipeline.rate_queue(exclude, page)` drops rated, "haven't seen" (`rate_skips` table: `store.add_skip/get_skips/remove_skip`) and watchlisted titles, reading up to 5 list pages per call. Web: `GET /api/rate/queue`, `POST/DELETE /api/rate/skip`, panel on the Ratings tab (half-star picker; keys 1-5, Shift+digit for a half less, S, U for Undo; its requests run one at a time); CLI `quickrate [--tv]`. Skips only hide titles from quick rate, never from suggestions. Import: `importer.parse(text)` reads a Letterboxd `ratings.csv` or IMDb ratings export (detected by columns; IMDb keeps movies, TV movies, series and mini-series); Letterboxd stars are used as is and IMDb points are halved (9/10 = 4.5); `store.import_ratings` saves in one transaction and keeps existing ratings (case-insensitive) unless `overwrite`. Web `POST /api/import/preview` (saves nothing) and `POST /api/import` take the CSV text as JSON (8 MB request limit); CLI `import FILE [--dry-run] [--overwrite]`. `store._db` runs `_upgrade` once per database per process: the `IF NOT EXISTS` schema (tables added later), and for a schema-1 database the ratings table is rebuilt for half stars after copying the file to `movie-picker.db.before-half-stars`.

- Ratings are 0.5-5 in half stars (`ratings.rating REAL` with a CHECK, `meta.schema_version` 2). `store.check_rating` validates every write (CLI, web, import, mark watched) and returns an int when whole, so JSON shows 4, not 4.0. The page shows halves as ½ (`starText`, `fmtRating`).

- TV shows: one `media` value (`"movie"` default, or `"tv"`) runs through every layer. `TmdbClient(media="tv")` uses the `/search/tv`, `/tv/{id}` endpoints and TMDB's `name`/`first_air_date` fields; `Movie.media` and `Movie.url` carry it to the output. Pipeline entry points, `recommender.suggest/similar` and the store take `media=`; TV ratings and watchlist rows have `media = 'tv'`; returned watchlist items have `"media": "tv"` (no key = movie). Claude sees the same-media ratings, plus the other media's ratings as a taste hint (`other_ratings`). CLI: `--tv` on rate, ratings, suggest, similar, lookup and watchlist; web: a `media` field in the JSON bodies.

Design rule: Claude only proposes and explains; availability and scores must always come from the APIs, never from the model.

- TMDB display details: `TmdbClient.details_full` returns `(providers, imdb_id, Info)` from the same details call (appends `credits,videos,release_dates` or `content_ratings` for TV). `Info` holds poster/backdrop URLs, overview, genres, runtime, seasons, directors (TV: creators), top cast, age rating for the user's country (fallback US) and a YouTube trailer. Display only, never used for filtering. `pipeline._details` falls back to `details()` + empty `Info` for clients without `details_full` (test fakes); `Result.info` carries it to the CLI output and the web JSON.
- `src/movie_pick/omdb.py`: `OmdbClient.get_scores(imdb_id)` returns IMDb (0-10) and Rotten Tomatoes (0-100). The IMDb id comes from `TmdbClient.imdb_id`, so OMDb is looked up by id, not title. Scores are optional: without `OMDB_API_KEY` the pipeline skips them, but `--min-imdb`/`--min-rt` then fail with a clear error. Unscored titles fail any threshold. If OMDb breaks mid-run (e.g. daily limit) and no threshold was set, the run continues unscored with a note.
- Ranking (`pipeline.rank`): 50% Claude's order, 50% average of available scores (neutral 0.5 if unscored). Applied only to the first `count` survivors, which keeps OMDb calls low.

## Conventions

- API keys come only from env vars `ANTHROPIC_API_KEY`, `TMDB_API_KEY`, `OMDB_API_KEY`; never store or commit them.
- Default model is `claude-sonnet-5-5`, overridable via `MOVIE_PICK_MODEL`.
- All external calls (Claude, TMDB, OMDb) must be mocked in tests.
- Use official APIs only; no scraping of IMDb or Rotten Tomatoes.

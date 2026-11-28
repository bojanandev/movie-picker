---
name: new-feature
description: Checklist for adding or changing a feature in movie-pick (CLI, web UI, pipeline, store, or an API client). Use when implementing an item from TODO.md or any change that touches more than one module, so the CLI and web stay in sync, external calls stay mocked, and the docs stay current.
---

# Adding a feature to movie-pick

Work through these steps in order. Read `CLAUDE.md` first if it is not already in context.

## 1. Place the code

- Pure logic and API orchestration go in `src/movie_pick/pipeline.py` (or the matching client module: `tmdb.py`, `omdb.py`, `recommender.py`). Persistence goes in `store.py`.
- `cli.py` and `web.py` stay thin: they parse input, call the pipeline/store, and print or return JSON.
- User-facing failures raise one of the errors in `pipeline.USER_ERRORS`, so the CLI exits with code 2 and the web API returns HTTP 400. Do not add a separate error path in only one front end.
- Design rule: Claude only proposes and explains. Streaming availability and IMDb/RT scores always come from TMDB/OMDb, never from the model.

## 2. Keep both front ends in step

If the feature is user-visible, add it to both the CLI subcommands and the web UI (`web.py` route under `/api/*` plus `templates/index.html`). In the page, insert server text with `textContent`, never `innerHTML`. New POST/DELETE routes must accept JSON only, so the existing `before_request` guard covers them.

## 3. Test it

- Add tests next to the closest existing file in `tests/`. Call `cli.main([...])` directly and assert on the exit code and `capsys` output, or use the Flask test client for the web.
- Every external call (Claude, Gemini, TMDB, OMDb) is faked: pass a fake `client` object or monkeypatch the pipeline function. No test may hit the network.
- Tests must not touch real data; the autouse `tmp_path` fixture sets `MOVIE_PICK_DATA` for you.
- Run the suite: `.\.venv\Scripts\python -m pytest -q`. The project hook also runs it after each edit; fix any failure it reports before moving on.

## 4. Update the docs

- Add or adjust the module's bullet under **Architecture** in `CLAUDE.md` (keep it short; one or two sentences per behaviour).
- Tick the item in `TODO.md`, or add a follow-up item for anything you left out on purpose.

## 5. Before committing

- No API keys, `.env` contents, or personal data in code, tests, or sample data. `git status` must not list `.env`, `data/`, or `API/`.
- Keep Valtech and client data out of the project.
- Commit on a branch and open a pull request rather than pushing to `main`.

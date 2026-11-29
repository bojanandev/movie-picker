# TODO

- [ ] **Phase 5: polish and learning goals**
  - [x] `git init` and a personal GitHub repo (not a Valtech repo). Check that `.env`, `data/` and `api/` stay ignored before the first commit.
  - [x] A hook that runs pytest after edits (`.claude/settings.json` + `.claude/hooks/pytest_after_edit.py`).
  - [x] A small custom skill for this project (`.claude/skills/new-feature`).
  - [ ] Optional: try `/ship` for the first pull request.
  - [x] Optional: add the server-side refusal fallback for Claude requests.

- [x] **Add TV shows** (not only movies): suggestions, lookup, similar, watchlist and ratings.
  - Notes: TMDB has parallel TV endpoints (`/search/tv`, `/tv/{id}`, `/tv/{id}/recommendations`, watch providers and external ids via `append_to_response`). OMDb returns IMDb/RT data for series too. Needs a `kind` (movie or show) on watchlist items and ratings, a movie/show switch in the CLI and web page, and TMDB links under `/tv/{id}`. Decided: a `--tv` flag on the CLI commands and a Movies/TV switch on the web page.

- [x] **Work on the design** of the web UI (`templates/index.html`): layout, typography, colours and overall look and feel.
  - Done: "Cinema night" dark style (with a light theme toggle), tabs for Discover / Watchlist / Ratings / Settings, and TMDB details on every card (poster, director or creators, cast, genres, runtime, age rating for your country with US fallback, trailer, plot).

- [x] **Build a claude.ai artifact version of the app** (after the redesign).
  - Done: a JS page with Discover (Claude picks via the artifact's own Claude access), Watchlist (posters, streaming, scores), Ratings and Setup, data in the artifact database, and a manual two-way sync (`/sync-artifact`, newest change wins).
  - Answer to the open question: no, the page cannot call TMDB/OMDb (its network is blocked), so no keys go near it. The local sync fetches details and uploads posters instead.
  - Possible follow-ups: quick rate and CSV import in the artifact; install it in the desktop app; prune tombstones older than a few months.

- [x] **Move data storage to SQLite** in a user data folder outside the repo (e.g. `%APPDATA%\movie-picker`), instead of JSON files in `data/`. Include a one-time migration of the existing JSON files (ratings, TV ratings, watchlist, services, config).

- [x] **Easier rating**, since suggestions improve with more ratings.
  - Done: a "Quick rate" panel on the Ratings tab (well-known titles from TMDB, 1-5 stars or "Haven't seen", keys 1-5/S/U, Undo; CLI `quickrate`), and importing Letterboxd `ratings.csv` or the IMDb ratings export with a preview (web Ratings tab; CLI `import FILE [--dry-run] [--overwrite]`). Ratings allow half stars (0.5-5) everywhere.
  - Possible follow-up: a way to reset the "Haven't seen" list.

- [x] **Mark as watched** from the watchlist: move a title to watched and rate it in one step.
  - Done: the rating is required (half-star picker on the web, Save disabled until picked; CLI needs RATING).

- [x] **Suggest movies based on your taste**: one-click "For you" picks from your ratings alone (default Discover mode; CLI `suggest` with no request). Long rating lists send only the highest and lowest rated titles.

- [ ] **"Not interested"** button to dismiss a suggestion so it doesn't come back (store dismissed titles and exclude them from future suggestions).

- [ ] **Mood and quick filters** for suggestions: runtime under 2 hours, genre, family-friendly age rating, "only on my services".

- [ ] **Availability alerts**: a notice when a watchlist title becomes available on one of your services (check TMDB watch providers on start or on a schedule).

- [ ] **Backup and export** of the SQLite data (e.g. a CLI command and a Settings button to export to JSON/CSV and restore).

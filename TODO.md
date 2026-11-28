# TODO

- [ ] **Phase 5: polish and learning goals**
  - [ ] `git init` and a personal GitHub repo (not a Valtech repo). Check that `.env`, `data/` and `api/` stay ignored before the first commit.
  - [ ] A hook that runs pytest after edits.
  - [ ] A small custom skill for this project.
  - [ ] Optional: try `/ship` for the first pull request, and add the server-side refusal fallback for Claude requests.

- [ ] **Add TV shows** (not only movies): suggestions, lookup, similar, watchlist and ratings.
  - Notes: TMDB has parallel TV endpoints (`/search/tv`, `/tv/{id}`, `/tv/{id}/recommendations`, watch providers and external ids via `append_to_response`). OMDb returns IMDb/RT data for series too. Needs a `kind` (movie or show) on watchlist items and ratings, a movie/show switch in the CLI and web page, and TMDB links under `/tv/{id}`. Decide whether shows are separate commands or a `--shows` flag.

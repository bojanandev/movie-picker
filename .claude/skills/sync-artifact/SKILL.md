---
name: sync-artifact
description: Two-way sync between the local movie-pick database and the Movie Picker claude.ai artifact (ratings, watchlist, services, country; newest change wins). Use when the user says "sync", "sync the artifact" or runs /sync-artifact.
---

# Sync the Movie Picker artifact

The merge logic lives in `src/movie_pick/sync.py` (read its docstring if something looks off).
You only move files between the artifact database and the CLI. Work in the repo root;
the working folder is `.sync` (gitignored). Run every command with `.\.venv\Scripts\movie-pick`.

1. **Artifact URL.** Read `MOVIE_PICK_ARTIFACT_URL` from `.env`. If it is missing, ask the user
   for the artifact link and add the line to `.env`.
2. **Read the artifact.** Delete `.sync\remote` if it exists. Then `ArtifactData` `list`,
   collection `state`, `query.limit` 100, `out_dir` = `<repo>\.sync\remote`. Write
   `.sync\versions.json` with each listed document's version, e.g.
   `{"ratings-movie": 4, "ratings-tv": 2, "services": 1, "settings": 1, "sync": 7, "watchlist": 5}`
   (`{}` when nothing was listed).
3. **Pull.** `movie-pick sync pull .sync`. It applies newer artifact changes locally, looks up
   watchlist details on TMDB/OMDb and downloads posters that are not uploaded yet.
4. **Posters.** If `.sync\uploads.json` lists files, upload them in one `Artifact` call
   (`asset: true`, the artifact `url`, `file_paths` as repo-relative paths like
   `.sync/posters/movie-62.jpg`, at most 25 per call). Write `.sync\assets.json` as
   `{"movie-62.jpg": "<asset id>", ...}` from the result, then run `movie-pick sync assets .sync`.
5. **Push.** `movie-pick sync push .sync`, then send `.sync\batch.json` as the `writes` of one
   `ArtifactData` `batch` call (copy the entries exactly; they carry `if_version`).
   If the batch is refused because a document changed (someone used the page meanwhile),
   start again at step 2, once.
6. **Report** in two or three lines: what came from the artifact (pull count), what went to it
   (push counts) and any notes the pull printed.

Notes: the local web server on port 5000 reads the same database, so it shows pulled changes
on its next page load. Nothing in the artifact may come from the model: details and scores
come from TMDB/OMDb in step 3 only.

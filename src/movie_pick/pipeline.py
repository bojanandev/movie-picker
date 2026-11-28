"""Pipelines: candidates (Claude or TMDB) -> TMDB verify -> OMDb scores -> subscription filter."""
import os
from dataclasses import dataclass

from . import recommender
from .omdb import OmdbClient, OmdbError, Scores
from .tmdb import Info, Movie, TmdbClient, TmdbError, check_media, normalize

OVER_GENERATE = 3  # ask Claude for count * 3 candidates, since filtering removes some
FOR_YOU_OVER_GENERATE = 4


class PipelineError(Exception):
    """A user-facing setup problem (no country, no services, no OMDb key)."""


# Errors whose message is meant for the user; the CLI and web UI show them as-is.
USER_ERRORS = (ValueError, recommender.RecommenderError, PipelineError, TmdbError, OmdbError)


@dataclass
class Result:
    pick: recommender.Pick
    movie: Movie
    providers: list[str]
    scores: Scores | None = None
    info: Info | None = None  # poster, director, cast etc. (display only)


def _details(tmdb, movie_id, country):
    """(providers, imdb_id, Info) in one TMDB call. Clients without details_full
    (simple test fakes) get an empty Info."""
    full = getattr(tmdb, "details_full", None)
    if full is not None:
        return full(movie_id, country)
    providers, imdb_id = tmdb.details(movie_id, country)
    return providers, imdb_id, Info()


def on_service(providers: list[str], services: list[str]) -> bool:
    """Loose name match so 'Prime Video' matches TMDB's 'Amazon Prime Video'."""
    wanted = [normalize(s) for s in services]
    return any(
        w and (w in normalize(p) or normalize(p) in w)
        for p in providers if normalize(p)
        for w in wanted
    )


def passes(scores: Scores | None, min_imdb, min_rt) -> bool:
    """Unknown scores fail a threshold that was asked for."""
    if min_imdb is not None and (scores is None or scores.imdb is None or scores.imdb < min_imdb):
        return False
    if min_rt is not None and (scores is None or scores.rt is None or scores.rt < min_rt):
        return False
    return True


def rank(results: list[Result]) -> list[Result]:
    """Blend the source's order (fit) with critic scores, half and half.

    Results arrive in the source's order. A title with no scores gets a neutral 0.5.
    """
    n = len(results)

    def key(item):
        i, r = item
        fit = 1 - i / n
        parts = []
        if r.scores and r.scores.imdb is not None:
            parts.append(r.scores.imdb / 10)
        if r.scores and r.scores.rt is not None:
            parts.append(r.scores.rt / 100)
        score = sum(parts) / len(parts) if parts else 0.5
        return -(0.5 * fit + 0.5 * score)

    return [r for _, r in sorted(enumerate(results), key=key)]


def _check_setup(country, services, any_service):
    if not country:
        raise PipelineError("Set your country first: movie-pick config country NL")
    if not services and not any_service:
        raise PipelineError(
            "No streaming services saved. Add one (movie-pick services add Netflix) "
            "or use --any-service."
        )


def _omdb(omdb_client, required: bool):
    """The OMDb client, or None if scores are optional and no key is set."""
    if omdb_client is not None:
        return omdb_client
    if required or os.environ.get("OMDB_API_KEY"):
        try:
            return OmdbClient()
        except OmdbError as e:
            raise PipelineError(str(e)) from e  # only reached when thresholds need it
    return None


def _collect(entries, tmdb, omdb, services, country, any_service, count, min_imdb, min_rt,
             exclude=(), rated=()):
    """Filter (pick, movie-or-None) entries; a None movie is verified on TMDB first.

    `exclude` holds titles to leave out (the watchlist); `rated` the user's rated titles,
    matched on TMDB's title so a model's different spelling still counts as seen.
    """
    wants_scores = min_imdb is not None or min_rt is not None
    excluded = {normalize(t) for t in exclude}
    seen_titles = {normalize(t) for t in rated}
    results, unverified, off_service, low_score, on_list = [], 0, 0, 0, 0
    already_rated = 0
    notes, seen, kept = [], set(), {}
    for pick, movie in entries:
        if movie is None:
            movie = tmdb.find_movie(pick.title, pick.year)
        if movie is None:
            unverified += 1
            continue
        if movie.id in seen:  # same film listed twice (e.g. two models, different spelling)
            if movie.id in kept:
                first = kept[movie.id].pick
                first.sources = first.sources + [s for s in pick.sources if s not in first.sources]
            continue
        seen.add(movie.id)
        if normalize(movie.title) in seen_titles or normalize(pick.title) in seen_titles:
            already_rated += 1
            continue
        if normalize(movie.title) in excluded:
            on_list += 1
            continue
        providers, imdb_id, info = _details(tmdb, movie.id, country)
        if not any_service and not on_service(providers, services):
            off_service += 1
            continue
        scores = None
        if omdb is not None:
            try:
                scores = omdb.get_scores(imdb_id) if imdb_id else Scores()
            except OmdbError as e:
                if wants_scores:
                    raise
                notes.append(f"Scores unavailable: {e}")
                omdb = None
        if not passes(scores, min_imdb, min_rt):
            low_score += 1
            continue
        results.append(Result(pick, movie, providers, scores, info))
        kept[movie.id] = results[-1]
        if len(results) == count:
            break

    if unverified:
        notes.append(f"{unverified} suggestion(s) not found on TMDB and skipped.")
    if off_service:
        notes.append(f"{off_service} verified title(s) not on your services and skipped.")
    if already_rated:
        notes.append(f"{already_rated} title(s) you already rated skipped.")
    if on_list:
        notes.append(f"{on_list} title(s) already on your watchlist skipped.")
    if low_score:
        notes.append(f"{low_score} title(s) below your score threshold (or unscored) skipped.")
    if len(results) < count:
        notes.append(f"Only {len(results)} of {count} found. Try a broader request or --any-service.")
    return rank(results), notes


def run(kind, text, ratings, services, country, any_service=False, count=5,
        min_imdb=None, min_rt=None,
        claude_client=None, tmdb_client=None, omdb_client=None, exclude=(),
        media="movie", other_ratings=None, ai=None):
    """The AI proposes titles. Return (results, notes). kind is 'suggest' or 'similar'.

    ai is 'claude', 'gemini' or 'both' (None: MOVIE_PICK_PROVIDER). With 'both',
    claude_client may be a dict {"claude": ..., "gemini": ...}.

    media is 'movie' or 'tv'; `ratings` are of that media, `other_ratings` of the other one
    (shown to Claude as a taste hint only).
    """
    check_media(media)
    _check_setup(country, services, any_service)
    omdb = _omdb(omdb_client, min_imdb is not None or min_rt is not None)
    tmdb = tmdb_client or TmdbClient(media=media)
    tmdb.check()  # fail on bad TMDB credentials before the paid Claude call
    ai_notes = []
    options = dict(client=claude_client, media=media, other_ratings=other_ratings, ai=ai,
                   notes=ai_notes)
    if kind == "for_you":
        # The prompt shows only the best and worst rated titles of a long list, so more
        # picks hit something already rated: ask for a few more.
        candidates = recommender.for_you(ratings, count=count * FOR_YOU_OVER_GENERATE, **options)
    else:
        ask = recommender.suggest if kind == "suggest" else recommender.similar
        candidates = ask(text, ratings, count=count * OVER_GENERATE, **options)
    results, notes = _collect([(p, None) for p in candidates], tmdb, omdb, services, country,
                              any_service, count, min_imdb, min_rt, exclude, rated=ratings)
    return results, ai_notes + notes


def run_tmdb_similar(title, ratings, services, country, any_service=False, count=5,
                     min_imdb=None, min_rt=None, tmdb_client=None, omdb_client=None,
                     exclude=(), media="movie"):
    """No Claude: TMDB's own recommendations for a title. Return (results, notes)."""
    check_media(media)
    _check_setup(country, services, any_service)
    omdb = _omdb(omdb_client, min_imdb is not None or min_rt is not None)
    tmdb = tmdb_client or TmdbClient(media=media)
    tmdb.check()
    source = tmdb.find_movie(title, exact=False)
    if source is None:
        raise PipelineError(f"Could not find '{title}' on TMDB.")
    rated = {normalize(t) for t in ratings} | {normalize(source.title)}
    reason = f"TMDB recommends it for fans of {source.title}."
    entries = [
        (recommender.Pick(m.title, m.year or 0, reason), m)
        for m in tmdb.recommendations(source.id)
        if m.id != source.id and normalize(m.title) not in rated
    ]
    return _collect(entries, tmdb, omdb, services, country, any_service, count, min_imdb, min_rt,
                    exclude)


def watchlist_status(items, country, tmdb_client=None, omdb_client=None):
    """No Claude: streaming and scores for each watchlist item (movies and shows).

    Returns ([(watchlist item, Result)], notes). A title TMDB can't find, or a
    per-item failure, becomes a note and doesn't stop the others.
    """
    if not country:
        raise PipelineError("Set your country first: movie-pick config country NL")
    omdb = _omdb(omdb_client, False)
    clients = {}

    def client_for(media):
        if tmdb_client is not None:
            return tmdb_client
        if media not in clients:
            clients[media] = TmdbClient(media=media)
        return clients[media]

    client_for("movie").check()
    pairs, notes = [], []
    for item in items:
        title = item["title"]
        tmdb = client_for("tv" if item.get("media") == "tv" else "movie")
        try:
            movie = (tmdb.find_movie(title, item.get("year"), exact=False)
                     or tmdb.find_movie(title, None, exact=False))
            if movie is None:
                notes.append(f"'{title}' was not found on TMDB.")
                continue
            providers, imdb_id, info = _details(tmdb, movie.id, country)
        except TmdbError as e:
            notes.append(f"'{title}': {e}")
            continue
        scores = None
        if omdb is not None:
            try:
                scores = omdb.get_scores(imdb_id) if imdb_id else Scores()
            except OmdbError as e:
                notes.append(f"Scores unavailable: {e}")
                omdb = None
        pairs.append((item, Result(recommender.Pick(movie.title, movie.year or 0, ""),
                                   movie, providers, scores, info)))
    return by_imdb(pairs), notes


def by_imdb(pairs):
    """(item, Result) pairs sorted by IMDb rating, highest first; unscored last.

    The sort is stable, so equal or missing scores keep the watchlist's order.
    """
    def key(pair):
        imdb = pair[1].scores.imdb if pair[1].scores else None
        return (imdb is None, -(imdb or 0))
    return sorted(pairs, key=key)


def lookup(title, country, tmdb_client=None, omdb_client=None, media="movie"):
    """No Claude: where one title streams and its scores. Return (Result, notes)."""
    check_media(media)
    if not country:
        raise PipelineError("Set your country first: movie-pick config country NL")
    omdb = _omdb(omdb_client, False)
    tmdb = tmdb_client or TmdbClient(media=media)
    tmdb.check()
    movie = tmdb.find_movie(title, exact=False)
    if movie is None:
        raise PipelineError(f"Could not find '{title}' on TMDB.")
    providers, imdb_id, info = _details(tmdb, movie.id, country)
    notes, scores = [], None
    if omdb is not None:
        try:
            scores = omdb.get_scores(imdb_id) if imdb_id else Scores()
        except OmdbError as e:
            notes.append(f"Scores unavailable: {e}")
    return (Result(recommender.Pick(movie.title, movie.year or 0, ""), movie, providers, scores,
                   info), notes)


RATE_PAGES_PER_CALL = 5  # TMDB list pages tried per request before giving up


def rate_queue(exclude, page=1, want=10, tmdb_client=None, media="movie"):
    """Well-known titles to rate on the quick rate screen, skipping `exclude` (rated,
    "haven't seen" and watchlisted titles; compared ignoring case and punctuation).
    Return (list of (Movie, Info), next page to ask for, or None when TMDB has no more)."""
    check_media(media)
    if not isinstance(page, int) or not 1 <= page <= 500:  # TMDB's own page limit
        raise ValueError("page must be a whole number from 1 to 500")
    tmdb = tmdb_client or TmdbClient(media=media)
    skip = {normalize(t) for t in exclude}
    out = []
    for _ in range(RATE_PAGES_PER_CALL):
        batch = tmdb.well_known(page)
        page += 1
        for movie, info in batch:
            key = normalize(movie.title)
            if key and key not in skip:
                skip.add(key)
                out.append((movie, info))
        if not batch or page > 500:
            return out, None
        if len(out) >= want:
            break
    return out, page

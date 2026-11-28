"""Local web interface. Single user, bound to 127.0.0.1; keys never reach the browser."""
import os
import time
from functools import wraps
from urllib.parse import urlparse

from flask import Flask, jsonify, render_template, request

from . import importer, pipeline, recommender, store
from .cli import MAX_COUNT

ALLOWED_HOSTS = {"localhost", "127.0.0.1"}
WATCH_CACHE_SECONDS = 6 * 3600  # streaming/scores for watchlist cards, per title
MAX_UPLOAD_BYTES = 8 * 1024 * 1024  # a CSV export sent as JSON text
KINDS = ("for_you", "suggest", "similar", "similar_claude")


def _error(message: str, status: int = 400):
    return jsonify(error=message), status


def _body() -> dict:
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise ValueError("expected a JSON object")
    return data


def _text(data: dict, key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key} is required")
    return value.strip()


def _number(data: dict, key: str, kind):
    value = data.get(key)
    if value in (None, ""):
        return None
    try:
        return kind(value)
    except (TypeError, ValueError):
        raise ValueError(f"{key} must be a number") from None


def _media(data: dict) -> str:
    """'movie' (default) or 'tv'."""
    media = data.get("media") or "movie"
    if media not in ("movie", "tv"):
        raise ValueError("media must be 'movie' or 'tv'")
    return media


def _info_json(info) -> dict:
    if info is None:
        return {}
    return {
        "poster": info.poster, "backdrop": info.backdrop, "overview": info.overview,
        "genres": info.genres, "runtime": info.runtime, "seasons": info.seasons,
        "directors": info.directors, "cast": info.cast,
        "certification": info.certification,
        "certification_country": info.certification_country, "trailer": info.trailer,
    }


def _result_json(r: pipeline.Result, services: list[str]) -> dict:
    return {
        "title": r.movie.title,
        "id": r.movie.id,
        "media": r.movie.media,
        "tmdb_url": r.movie.url,
        "year": r.movie.year or r.pick.year,
        "reason": r.pick.reason,
        "sources": r.pick.sources,
        "providers": r.providers,
        "mine": [p for p in r.providers if pipeline.on_service([p], services)],
        "imdb": r.scores.imdb if r.scores else None,
        "rt": r.scores.rt if r.scores else None,
        **_info_json(r.info),
    }


def api(view):
    """Turn user-facing errors into {error: ...} with HTTP 400."""
    @wraps(view)
    def wrapper(*args, **kwargs):
        try:
            return view(*args, **kwargs)
        except pipeline.USER_ERRORS as e:
            return _error(str(e))
    return wrapper


def create_app() -> Flask:
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_BYTES
    # (country, media, lower title) -> (time, result json without "mine"). In memory only,
    # so the Watchlist tab can show full cards on every visit without re-asking TMDB/OMDb.
    watch_cache: dict[tuple, tuple[float, dict]] = {}

    @app.before_request
    def guard():
        # Blocks DNS rebinding (Host) and cross-site requests (Origin, content type).
        if request.host.rsplit(":", 1)[0] not in ALLOWED_HOSTS:
            return _error("forbidden host", 403)
        origin = request.headers.get("Origin")
        if origin and urlparse(origin).netloc != request.host:
            return _error("forbidden origin", 403)
        if request.method in ("POST", "DELETE") and not request.is_json:
            return _error("Content-Type must be application/json", 415)

    @app.get("/")
    def index():
        return render_template("index.html", max_count=MAX_COUNT)

    @app.get("/api/state")
    def state():
        return jsonify(
            ratings=store.get_ratings(),
            tv_ratings=store.get_ratings("tv"),
            services=store.get_services(),
            country=store.get_country(),
            watchlist=store.get_watchlist(),
            provider=os.environ.get("MOVIE_PICK_PROVIDER", "claude").strip().lower() or "claude",
            keys={  # booleans only, never values
                "anthropic": bool(os.environ.get("ANTHROPIC_API_KEY")),
                "gemini": bool(os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")),
                "tmdb": bool(os.environ.get("TMDB_READ_TOKEN") or os.environ.get("TMDB_API_KEY")),
                "omdb": bool(os.environ.get("OMDB_API_KEY")),
            },
        )

    @app.post("/api/rate")
    @api
    def rate():
        data = _body()
        rating = _number(data, "rating", float)
        if rating is None:
            raise ValueError("rating is required")
        store.set_rating(_text(data, "title"), rating, _media(data))
        return jsonify(ok=True)

    @app.delete("/api/rate")
    @api
    def unrate():
        data = _body()
        return jsonify(removed=store.remove_rating(_text(data, "title"), _media(data)))

    @app.get("/api/rate/queue")
    @api
    def rate_queue():
        media = _media(request.args)
        page = _number(request.args, "page", int) or 1
        exclude = [*store.get_ratings(media), *store.get_skips(media),
                   *(w["title"] for w in store.get_watchlist(media))]
        cards, next_page = pipeline.rate_queue(exclude, page, media=media)
        return jsonify(next_page=next_page, cards=[{
            "title": m.title, "year": m.year, "id": m.id, "media": m.media,
            "tmdb_url": m.url, "poster": info.poster, "overview": info.overview,
        } for m, info in cards])

    @app.post("/api/rate/skip")
    @api
    def rate_skip():
        data = _body()
        store.add_skip(_text(data, "title"), _media(data))
        return jsonify(ok=True)

    @app.delete("/api/rate/skip")
    @api
    def rate_unskip():
        data = _body()
        return jsonify(removed=store.remove_skip(_text(data, "title"), _media(data)))

    @app.post("/api/import/preview")
    @api
    def import_preview():
        parsed = importer.parse(_text(_body(), "csv"))
        current = {m: {t.lower(): v for t, v in store.get_ratings(m).items()}
                   for m in ("movie", "tv")}
        return jsonify(source=parsed.source, skipped=parsed.skipped, rows=[{
            "title": r.title, "year": r.year, "media": r.media, "rating": r.rating,
            "original": r.original, "current": current[r.media].get(r.title.lower()),
        } for r in parsed.rows])

    @app.post("/api/import")
    @api
    def import_apply():
        data = _body()
        parsed = importer.parse(_text(data, "csv"))
        overwrite = bool(data.get("overwrite"))
        counts = {m: store.import_ratings([(r.title, r.rating) for r in parsed.rows
                                           if r.media == m], m, overwrite)
                  for m in ("movie", "tv")}
        return jsonify(source=parsed.source, skipped=parsed.skipped, **counts)

    @app.post("/api/services")
    @api
    def add_service():
        store.add_service(_text(_body(), "name"))
        return jsonify(ok=True)

    @app.delete("/api/services")
    @api
    def remove_service():
        return jsonify(removed=store.remove_service(_text(_body(), "name")))

    @app.post("/api/country")
    @api
    def country():
        store.set_country(_text(_body(), "code"))
        return jsonify(ok=True)

    @app.post("/api/suggest")
    @api
    def suggest():
        data = _body()
        # suggest = mood via AI; for_you = AI from ratings only (no text);
        # similar = TMDB recommendations; similar_claude = via AI
        kind = data.get("kind", "suggest")
        if kind not in KINDS:
            raise ValueError("kind must be one of: " + ", ".join(KINDS))
        count = _number(data, "count", int) or 5
        if not 1 <= count <= MAX_COUNT:
            raise ValueError(f"count must be a whole number from 1 to {MAX_COUNT}")
        text = None if kind == "for_you" else _text(data, "text")
        media = _media(data)
        other = "movie" if media == "tv" else "tv"
        services = store.get_services()
        common = (store.get_ratings(media), services, store.get_country(),
                  bool(data.get("any_service")), count)
        options = {"min_imdb": _number(data, "min_imdb", float),
                   "min_rt": _number(data, "min_rt", int), "media": media,
                   "exclude": [w["title"] for w in store.get_watchlist(media)]}
        ai = data.get("ai") or None
        if ai is not None and ai not in recommender.PROVIDERS:
            raise ValueError(f"ai must be one of: {', '.join(recommender.PROVIDERS)}")
        if kind == "similar":
            results, notes = pipeline.run_tmdb_similar(text, *common, **options)
        else:
            results, notes = pipeline.run(
                "similar" if kind == "similar_claude" else kind, text, *common, **options,
                other_ratings=store.get_ratings(other), ai=ai)
        return jsonify(results=[_result_json(r, services) for r in results], notes=notes)

    @app.post("/api/watchlist")
    @api
    def watch_add():
        data = _body()
        store.add_to_watchlist(_text(data, "title"), _number(data, "year", int) or None,
                               _number(data, "tmdb_id", int), _media(data))
        return jsonify(ok=True)

    @app.delete("/api/watchlist")
    @api
    def watch_remove():
        data = _body()
        return jsonify(removed=store.remove_from_watchlist(_text(data, "title"), _media(data)))

    @app.post("/api/watchlist/watched")
    @api
    def watch_done():
        data = _body()
        rating = _number(data, "rating", float)
        if rating is None:
            raise ValueError("rating is required")
        store.mark_watched(_text(data, "title"), rating, _media(data))
        return jsonify(ok=True)

    @app.post("/api/watchlist/check")
    @api
    def watch_check():
        refresh = bool(_body().get("refresh"))
        services, country = store.get_services(), store.get_country()
        items = store.get_watchlist()
        now = time.time()

        def key(item):
            return ((country or "").upper(), store.item_media(item), item["title"].lower())

        fresh = {} if refresh else {
            key(i): watch_cache[key(i)][1] for i in items
            if key(i) in watch_cache and now - watch_cache[key(i)][0] < WATCH_CACHE_SECONDS}
        todo = [i for i in items if key(i) not in fresh]
        notes = []
        if todo or not country:
            pairs, notes = pipeline.watchlist_status(todo, country)
            for item, r in pairs:
                data = {"watch_title": item["title"], "watch_media": store.item_media(item),
                        **_result_json(r, [])}
                data.pop("mine")
                watch_cache[key(item)] = (now, data)
                fresh[key(item)] = data
        results = []
        for item in items:
            data = fresh.get(key(item))
            if data is not None:
                mine = [p for p in data["providers"] if pipeline.on_service([p], services)]
                results.append({**data, "mine": mine})
        return jsonify(results=results, notes=notes)

    @app.post("/api/lookup")
    @api
    def lookup():
        data = _body()
        result, notes = pipeline.lookup(_text(data, "title"), store.get_country(),
                                        media=_media(data))
        return jsonify(result=_result_json(result, store.get_services()), notes=notes)

    return app


def run(port: int = 5000) -> None:
    print(f"movie-pick web UI: http://127.0.0.1:{port}  (Ctrl+C to stop)")
    create_app().run(host="127.0.0.1", port=port, debug=False)

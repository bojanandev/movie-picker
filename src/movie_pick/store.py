"""Local JSON storage for ratings, watchlist, streaming services and country.

Movies and TV shows: ratings live in one file per media type (ratings.json for movies,
tv_ratings.json for shows), and a watchlist item for a show carries "media": "tv"
(no key means a movie, so files from before TV support still load).
"""
import json
import os
from pathlib import Path

from .config import app_dir


def data_dir() -> Path:
    override = os.environ.get("MOVIE_PICK_DATA")
    path = Path(override) if override else app_dir() / "data"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _load(name: str, default):
    f = data_dir() / name
    if not f.exists():
        return default
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise ValueError(f"{f} is not valid JSON ({e.msg}). Fix or delete the file.") from e


def _save(name: str, value) -> None:
    (data_dir() / name).write_text(json.dumps(value, indent=2), encoding="utf-8")


# --- ratings: {title: rating}, one file per media type ---
RATING_FILES = {"movie": "ratings.json", "tv": "tv_ratings.json"}


def _rating_file(media: str) -> str:
    try:
        return RATING_FILES[media]
    except KeyError:
        raise ValueError(f"media must be 'movie' or 'tv' (got '{media}')") from None


def get_ratings(media: str = "movie") -> dict[str, int]:
    return _load(_rating_file(media), {})


def set_rating(title: str, rating: int, media: str = "movie") -> None:
    if not 1 <= rating <= 5:
        raise ValueError("rating must be between 1 and 5")
    if not title.strip():
        raise ValueError("title is required")
    ratings = get_ratings(media)
    ratings[title.strip()] = rating
    _save(_rating_file(media), ratings)


def remove_rating(title: str, media: str = "movie") -> bool:
    ratings = get_ratings(media)
    if ratings.pop(title.strip(), None) is None:
        return False
    _save(_rating_file(media), ratings)
    return True


# --- streaming services ---
def get_services() -> list[str]:
    return _load("services.json", [])


def add_service(name: str) -> None:
    services = get_services()
    if name.strip().lower() not in (s.lower() for s in services):
        services.append(name.strip())
        _save("services.json", services)


def remove_service(name: str) -> bool:
    services = get_services()
    kept = [s for s in services if s.lower() != name.strip().lower()]
    if len(kept) == len(services):
        return False
    _save("services.json", kept)
    return True


# --- watchlist: [{"title": str, "year": int | None, "tmdb_id"?: int, "media"?: "tv"}] ---
def get_watchlist(media: str | None = None) -> list[dict]:
    """All items, or only those of one media type."""
    items = _load("watchlist.json", [])
    if media is None:
        return items
    _rating_file(media)  # validates
    return [i for i in items if item_media(i) == media]


def item_media(item: dict) -> str:
    return "tv" if item.get("media") == "tv" else "movie"


def _same(a: str, b: str) -> bool:
    return a.strip().lower() == b.strip().lower()


def _match(item: dict, title: str, media: str) -> bool:
    return item_media(item) == media and _same(item["title"], title)


def add_to_watchlist(title: str, year: int | None = None, tmdb_id: int | None = None,
                     media: str = "movie") -> None:
    title = title.strip()
    if not title:
        raise ValueError("title is required")
    _rating_file(media)  # validates
    items = get_watchlist()
    existing = next((i for i in items if _match(i, title, media)), None)
    if existing is not None:
        if tmdb_id is not None and "tmdb_id" not in existing:  # fill in a missing link
            existing["tmdb_id"] = tmdb_id
            _save("watchlist.json", items)
        return  # already there
    item = {"title": title, "year": year}
    if tmdb_id is not None:
        item["tmdb_id"] = tmdb_id
    if media == "tv":
        item["media"] = "tv"
    items.append(item)
    _save("watchlist.json", items)


def remove_from_watchlist(title: str, media: str = "movie") -> bool:
    items = get_watchlist()
    kept = [i for i in items if not _match(i, title, media)]
    if len(kept) == len(items):
        return False
    _save("watchlist.json", kept)
    return True


def mark_watched(title: str, rating: int, media: str = "movie") -> None:
    """Take a title off the watchlist and rate it. Nothing changes if the input is invalid."""
    if not 1 <= rating <= 5:
        raise ValueError("rating must be between 1 and 5")
    item = next((i for i in get_watchlist() if _match(i, title, media)), None)
    if item is None:
        raise ValueError(f"'{title.strip()}' is not on your watchlist")
    remove_from_watchlist(title, media)
    set_rating(item["title"], rating, media)


# --- config ---
def get_country() -> str | None:
    return _load("config.json", {}).get("country")


def set_country(code: str) -> None:
    code = code.strip().upper()
    if len(code) != 2 or not code.isalpha():
        raise ValueError("country must be a 2-letter code, e.g. NL")
    cfg = _load("config.json", {})
    cfg["country"] = code
    _save("config.json", cfg)

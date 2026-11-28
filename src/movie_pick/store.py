"""Local JSON storage for ratings, streaming services and country."""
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


# --- ratings: {title: rating} ---
def get_ratings() -> dict[str, int]:
    return _load("ratings.json", {})


def set_rating(title: str, rating: int) -> None:
    if not 1 <= rating <= 5:
        raise ValueError("rating must be between 1 and 5")
    if not title.strip():
        raise ValueError("title is required")
    ratings = get_ratings()
    ratings[title.strip()] = rating
    _save("ratings.json", ratings)


def remove_rating(title: str) -> bool:
    ratings = get_ratings()
    if ratings.pop(title.strip(), None) is None:
        return False
    _save("ratings.json", ratings)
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


# --- watchlist: [{"title": str, "year": int | None}] ---
def get_watchlist() -> list[dict]:
    return _load("watchlist.json", [])


def _same(a: str, b: str) -> bool:
    return a.strip().lower() == b.strip().lower()


def add_to_watchlist(title: str, year: int | None = None, tmdb_id: int | None = None) -> None:
    title = title.strip()
    if not title:
        raise ValueError("title is required")
    items = get_watchlist()
    existing = next((i for i in items if _same(i["title"], title)), None)
    if existing is not None:
        if tmdb_id is not None and "tmdb_id" not in existing:  # fill in a missing link
            existing["tmdb_id"] = tmdb_id
            _save("watchlist.json", items)
        return  # already there
    item = {"title": title, "year": year}
    if tmdb_id is not None:
        item["tmdb_id"] = tmdb_id
    items.append(item)
    _save("watchlist.json", items)


def remove_from_watchlist(title: str) -> bool:
    items = get_watchlist()
    kept = [i for i in items if not _same(i["title"], title)]
    if len(kept) == len(items):
        return False
    _save("watchlist.json", kept)
    return True


def mark_watched(title: str, rating: int) -> None:
    """Take a title off the watchlist and rate it. Nothing changes if the input is invalid."""
    if not 1 <= rating <= 5:
        raise ValueError("rating must be between 1 and 5")
    item = next((i for i in get_watchlist() if _same(i["title"], title)), None)
    if item is None:
        raise ValueError(f"'{title.strip()}' is not on your watchlist")
    remove_from_watchlist(title)
    set_rating(item["title"], rating)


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

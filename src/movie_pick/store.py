"""Local SQLite storage for ratings, watchlist, streaming services and country.

The database (`movie-picker.db`) lives in a per-user data folder outside the repo:
`%APPDATA%\\movie-picker` on Windows, `$XDG_DATA_HOME/movie-picker` (default
`~/.local/share/movie-picker`) elsewhere. Set `MOVIE_PICK_DATA` to use another folder.

One-time migration: when the database does not exist yet, the old JSON files
(ratings.json, tv_ratings.json, watchlist.json, services.json, config.json) are read
from `json_dir()`, copied to `<data folder>/json-backup/`, and imported in one go.
The database is built in a temporary file and only moved into place once the import
succeeded, so a broken JSON file leaves nothing half-migrated. The JSON files are
never modified or deleted.

Movies and TV shows: every rating and watchlist row has a `media` column ("movie" or
"tv"). The public functions return the same shapes as the old JSON store.
"""
import json
import os
import shutil
import sqlite3
import sys
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .config import app_dir

DB_NAME = "movie-picker.db"
MEDIA = ("movie", "tv")
JSON_FILES = ("ratings.json", "tv_ratings.json", "watchlist.json", "services.json",
              "config.json")

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS ratings (
    media  TEXT NOT NULL CHECK (media IN ('movie', 'tv')),
    title  TEXT NOT NULL,
    rating REAL NOT NULL CHECK (rating BETWEEN 0.5 AND 5 AND rating * 2 = CAST(rating * 2 AS INTEGER)),
    updated_at INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (media, title)
);
CREATE TABLE IF NOT EXISTS watchlist (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    media   TEXT NOT NULL CHECK (media IN ('movie', 'tv')),
    title   TEXT NOT NULL,
    year    INTEGER,
    tmdb_id INTEGER,
    updated_at INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS services (
    id   INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    updated_at INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS config (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS rate_skips (
    media TEXT NOT NULL CHECK (media IN ('movie', 'tv')),
    title TEXT NOT NULL,
    PRIMARY KEY (media, title)
);
CREATE TABLE IF NOT EXISTS tombstones (
    kind       TEXT NOT NULL,
    media      TEXT NOT NULL,
    key        TEXT NOT NULL,
    title      TEXT NOT NULL,
    deleted_at INTEGER NOT NULL,
    PRIMARY KEY (kind, media, key)
);
CREATE TABLE IF NOT EXISTS sync_info (
    media      TEXT NOT NULL,
    key        TEXT NOT NULL,
    tmdb_id    INTEGER,
    info       TEXT NOT NULL,
    checked_at INTEGER NOT NULL,
    PRIMARY KEY (media, key)
);
CREATE TABLE IF NOT EXISTS sync_assets (file TEXT PRIMARY KEY, asset_id TEXT NOT NULL);
"""
_schema_checked: set[str] = set()  # databases already brought up to date in this process
SCHEMA_VERSION = "3"  # 2: ratings allow half stars (0.5-5); 3: change times for sync
TIMESTAMPED = ("ratings", "watchlist", "services")


def now_ms() -> int:
    """Change times are Unix milliseconds (the artifact page uses Date.now())."""
    return int(datetime.now(timezone.utc).timestamp() * 1000)


def _upgrade(path: Path, conn: sqlite3.Connection) -> None:
    """Bring an older database up to date: new tables, half-star ratings (version 2) and
    change times (version 3). Before changing the ratings table a copy of the database
    is saved next to it. Rows that existed before version 3 get updated_at = 0."""
    conn.executescript(SCHEMA)
    sql = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'ratings'").fetchone()[0]
    if "BETWEEN 1 AND 5" in sql:
        backup = path.with_name(path.name + ".before-half-stars")
        if not backup.exists():
            shutil.copy2(path, backup)
        new_table = SCHEMA.split("CREATE TABLE IF NOT EXISTS ratings")[1].split(";")[0]
        with conn:  # SQLite can't change a CHECK constraint, so the table is rebuilt
            conn.execute("CREATE TABLE ratings_v2" + new_table)
            conn.execute("INSERT INTO ratings_v2 (media, title, rating) "
                         "SELECT media, title, rating FROM ratings ORDER BY rowid")
            conn.execute("DROP TABLE ratings")
            conn.execute("ALTER TABLE ratings_v2 RENAME TO ratings")
    with conn:
        for table in TIMESTAMPED:
            columns = [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]
            if "updated_at" not in columns:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN updated_at INTEGER NOT NULL DEFAULT 0")
        conn.execute("INSERT OR REPLACE INTO meta VALUES ('schema_version', ?)", (SCHEMA_VERSION,))


def key_of(title: str) -> str:
    """How titles and service names are matched: trimmed, case ignored."""
    return title.strip().lower()


def _alive(conn, kind: str, media: str, title: str) -> None:
    conn.execute("DELETE FROM tombstones WHERE kind = ? AND media = ? AND key = ?",
                 (kind, media, key_of(title)))


def _bury(conn, kind: str, media: str, title: str, when: int | None = None) -> None:
    """Remember a deletion, so the sync can tell 'deleted here' from 'never existed'."""
    conn.execute("INSERT OR REPLACE INTO tombstones VALUES (?, ?, ?, ?, ?)",
                 (kind, media, key_of(title), title.strip(), now_ms() if when is None else when))


def check_rating(value) -> int | float:
    """A rating from 0.5 to 5 in half stars; returned as int when whole (4, not 4.0)."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError("rating must be a number from 0.5 to 5") from None
    if isinstance(value, bool) or not 0.5 <= number <= 5 or (number * 2) % 1:
        raise ValueError("rating must be from 0.5 to 5, in steps of 0.5")
    return int(number) if number.is_integer() else number


def _default_data_dir() -> Path:
    if sys.platform == "win32" and os.environ.get("APPDATA"):
        return Path(os.environ["APPDATA"]) / "movie-picker"
    base = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share"
    return Path(base) / "movie-picker"


def data_dir() -> Path:
    override = os.environ.get("MOVIE_PICK_DATA")
    path = Path(override) if override else _default_data_dir()
    path.mkdir(parents=True, exist_ok=True)
    return path


def db_path() -> Path:
    return data_dir() / DB_NAME


def json_dir() -> Path:
    """Where the old JSON files are read from for the one-time migration.

    `MOVIE_PICK_JSON_DIR` if set; else the `MOVIE_PICK_DATA` folder itself if that is set
    (so tests never see real data); else the old `data/` folder next to the app.
    """
    override = os.environ.get("MOVIE_PICK_JSON_DIR") or os.environ.get("MOVIE_PICK_DATA")
    return Path(override) if override else app_dir() / "data"


# --- connection and migration ---
def _connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


@contextmanager
def _db():
    """A connection for one operation: commits on success, rolls back on error, closes."""
    path = db_path()
    if not path.exists():
        _create_db(path)
    conn = _connect(path)
    try:
        if str(path) not in _schema_checked:
            _upgrade(path, conn)
            _schema_checked.add(str(path))
        with conn:
            yield conn
    finally:
        conn.close()


def _read_json(f: Path, default):
    if not f.exists():
        return default
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise ValueError(f"{f} is not valid JSON ({e.msg}). Fix or delete the file.") from e


def _create_db(path: Path) -> None:
    src = json_dir()
    data = {name: _read_json(src / name, None) for name in JSON_FILES}  # validates first
    found = [name for name, value in data.items() if value is not None]

    tmp = path.with_name(path.name + ".tmp")
    tmp.unlink(missing_ok=True)
    conn = _connect(tmp)
    try:
        with conn:
            conn.executescript(SCHEMA)
            _import(conn, data)
            conn.execute("INSERT INTO meta VALUES ('schema_version', ?)", (SCHEMA_VERSION,))
            if found:
                conn.execute("INSERT INTO meta VALUES ('migrated_from', ?)", (str(src),))
                conn.execute("INSERT INTO meta VALUES ('migrated_at', ?)",
                             (datetime.now(timezone.utc).isoformat(timespec="seconds"),))
    finally:
        conn.close()

    if found and src.resolve() != path.parent.resolve():
        backup = path.parent / "json-backup"
        backup.mkdir(exist_ok=True)
        for name in found:
            shutil.copy2(src / name, backup / name)
    try:
        tmp.replace(path)
    except OSError:  # another process created it first
        tmp.unlink(missing_ok=True)
        if not path.exists():
            raise


def _import(conn: sqlite3.Connection, data: dict) -> None:
    for media, name in (("movie", "ratings.json"), ("tv", "tv_ratings.json")):
        for title, rating in (data[name] or {}).items():
            conn.execute("INSERT OR REPLACE INTO ratings (media, title, rating) VALUES (?, ?, ?)",
                         (media, title, check_rating(rating)))
    for item in data["watchlist.json"] or []:
        conn.execute("INSERT INTO watchlist (media, title, year, tmdb_id) VALUES (?, ?, ?, ?)",
                     (item_media(item), item["title"], item.get("year"), item.get("tmdb_id")))
    for name in data["services.json"] or []:
        conn.execute("INSERT OR IGNORE INTO services (name) VALUES (?)", (name,))
    for key, value in (data["config.json"] or {}).items():
        conn.execute("INSERT OR REPLACE INTO config VALUES (?, ?)", (key, json.dumps(value)))


def migration_info() -> dict:
    """Where the database is and, if JSON was imported, where from and when."""
    with _db() as conn:
        meta = dict(conn.execute("SELECT key, value FROM meta").fetchall())
    return {"db": str(db_path()), "migrated_from": meta.get("migrated_from"),
            "migrated_at": meta.get("migrated_at")}


# --- ratings: {title: rating}, per media type ---
def _check_media(media: str) -> str:
    if media not in MEDIA:
        raise ValueError(f"media must be 'movie' or 'tv' (got '{media}')")
    return media


def get_ratings(media: str = "movie") -> dict[str, int | float]:
    _check_media(media)
    with _db() as conn:
        rows = conn.execute("SELECT title, rating FROM ratings WHERE media = ? ORDER BY rowid",
                            (media,)).fetchall()
    return {r["title"]: check_rating(r["rating"]) for r in rows}


def set_rating(title: str, rating: int | float, media: str = "movie") -> None:
    rating = check_rating(rating)
    if not title.strip():
        raise ValueError("title is required")
    _check_media(media)
    with _db() as conn:
        _save_rating(conn, media, title.strip(), rating)


def _save_rating(conn, media: str, title: str, rating, when: int | None = None) -> None:
    conn.execute("INSERT INTO ratings (media, title, rating, updated_at) VALUES (?, ?, ?, ?) "
                 "ON CONFLICT (media, title) DO UPDATE SET rating = excluded.rating, "
                 "updated_at = excluded.updated_at",
                 (media, title, rating, now_ms() if when is None else when))
    _alive(conn, "rating", media, title)


def remove_rating(title: str, media: str = "movie") -> bool:
    _check_media(media)
    with _db() as conn:
        cur = conn.execute("DELETE FROM ratings WHERE media = ? AND title = ?",
                           (media, title.strip()))
        if cur.rowcount:
            _bury(conn, "rating", media, title)
    return cur.rowcount > 0


# --- streaming services (names compared ignoring case, original order kept) ---
def import_ratings(rows: list[tuple[str, int | float]], media: str = "movie",
                   overwrite: bool = False) -> dict[str, int]:
    """Save many ratings in one transaction. A title that is already rated (ignoring case)
    keeps its rating unless overwrite=True. Returns counts: added, updated, kept."""
    _check_media(media)
    try:
        rows = [(title, check_rating(rating)) for title, rating in rows]
    except ValueError:
        raise ValueError("invalid rating in the import") from None
    for title, _rating in rows:
        if not title.strip():
            raise ValueError("a title in the import is empty")
    counts = {"added": 0, "updated": 0, "kept": 0}
    with _db() as conn:
        existing = {r["title"].lower(): (r["title"], r["rating"]) for r in conn.execute(
            "SELECT title, rating FROM ratings WHERE media = ?", (media,))}
        for title, rating in rows:
            title = title.strip()
            old = existing.get(title.lower())
            if old is None:
                _save_rating(conn, media, title, rating)
                counts["added"] += 1
            elif overwrite and old[1] != rating:
                _save_rating(conn, media, old[0], rating)
                counts["updated"] += 1
            else:
                counts["kept"] += 1
            existing[title.lower()] = (old[0] if old else title,
                                       rating if old is None or overwrite else old[1])
    return counts


def get_skips(media: str = "movie") -> list[str]:
    """Titles marked "haven't seen" on the quick rate screen."""
    _check_media(media)
    with _db() as conn:
        rows = conn.execute("SELECT title FROM rate_skips WHERE media = ? ORDER BY rowid",
                            (media,)).fetchall()
    return [r["title"] for r in rows]


def add_skip(title: str, media: str = "movie") -> None:
    if not title.strip():
        raise ValueError("title is required")
    _check_media(media)
    with _db() as conn:
        conn.execute("INSERT OR IGNORE INTO rate_skips VALUES (?, ?)", (media, title.strip()))


def remove_skip(title: str, media: str = "movie") -> bool:
    _check_media(media)
    with _db() as conn:
        cur = conn.execute("DELETE FROM rate_skips WHERE media = ? AND title = ?",
                           (media, title.strip()))
    return cur.rowcount > 0


def get_services() -> list[str]:
    with _db() as conn:
        return [r["name"] for r in conn.execute("SELECT name FROM services ORDER BY id")]


def add_service(name: str) -> None:
    with _db() as conn:
        cur = conn.execute("INSERT OR IGNORE INTO services (name, updated_at) VALUES (?, ?)",
                           (name.strip(), now_ms()))
        if cur.rowcount:
            _alive(conn, "service", "", name)


def remove_service(name: str) -> bool:
    with _db() as conn:
        cur = conn.execute("DELETE FROM services WHERE name = ?", (name.strip(),))
        if cur.rowcount:
            _bury(conn, "service", "", name)
    return cur.rowcount > 0


# --- watchlist: [{"title": str, "year": int | None, "tmdb_id"?: int, "media"?: "tv"}] ---
def _item(row: sqlite3.Row) -> dict:
    item = {"title": row["title"], "year": row["year"]}
    if row["tmdb_id"] is not None:
        item["tmdb_id"] = row["tmdb_id"]
    if row["media"] == "tv":
        item["media"] = "tv"
    return item


def _rows(conn, media: str | None = None) -> list[sqlite3.Row]:
    if media is None:
        return conn.execute("SELECT * FROM watchlist ORDER BY id").fetchall()
    return conn.execute("SELECT * FROM watchlist WHERE media = ? ORDER BY id",
                        (media,)).fetchall()


def get_watchlist(media: str | None = None) -> list[dict]:
    """All items, or only those of one media type."""
    if media is not None:
        _check_media(media)
    with _db() as conn:
        return [_item(r) for r in _rows(conn, media)]


def item_media(item: dict) -> str:
    return "tv" if item.get("media") == "tv" else "movie"


def _same(a: str, b: str) -> bool:
    return a.strip().lower() == b.strip().lower()


def _find(conn, title: str, media: str) -> sqlite3.Row | None:
    # Compared in Python so case folding works for non-ASCII titles too.
    return next((r for r in _rows(conn, media) if _same(r["title"], title)), None)


def add_to_watchlist(title: str, year: int | None = None, tmdb_id: int | None = None,
                     media: str = "movie") -> None:
    title = title.strip()
    if not title:
        raise ValueError("title is required")
    _check_media(media)
    with _db() as conn:
        existing = _find(conn, title, media)
        if existing is not None:
            if tmdb_id is not None and existing["tmdb_id"] is None:  # fill in a missing link
                conn.execute("UPDATE watchlist SET tmdb_id = ?, updated_at = ? WHERE id = ?",
                             (tmdb_id, now_ms(), existing["id"]))
            return  # already there
        conn.execute("INSERT INTO watchlist (media, title, year, tmdb_id, updated_at) "
                     "VALUES (?, ?, ?, ?, ?)", (media, title, year, tmdb_id, now_ms()))
        _alive(conn, "watchlist", media, title)


def remove_from_watchlist(title: str, media: str = "movie") -> bool:
    with _db() as conn:
        ids = [(r["id"],) for r in _rows(conn, media) if _same(r["title"], title)]
        conn.executemany("DELETE FROM watchlist WHERE id = ?", ids)
        if ids:
            _bury(conn, "watchlist", media, title)
    return bool(ids)


def mark_watched(title: str, rating: int | float, media: str = "movie") -> None:
    """Take a title off the watchlist and rate it, in one transaction.

    Nothing changes if the input is invalid.
    """
    rating = check_rating(rating)
    _check_media(media)
    with _db() as conn:
        row = _find(conn, title, media)
        if row is None:
            raise ValueError(f"'{title.strip()}' is not on your watchlist")
        conn.executemany("DELETE FROM watchlist WHERE id = ?",
                         [(r["id"],) for r in _rows(conn, media) if _same(r["title"], title)])
        _bury(conn, "watchlist", media, row["title"])
        _save_rating(conn, media, row["title"], rating)


# --- config (values stored as JSON text) ---
def _get_config(key: str):
    with _db() as conn:
        row = conn.execute("SELECT value FROM config WHERE key = ?", (key,)).fetchone()
    return None if row is None else json.loads(row["value"])


def get_country() -> str | None:
    return _get_config("country")


def set_country(code: str) -> None:
    code = code.strip().upper()
    if len(code) != 2 or not code.isalpha():
        raise ValueError("country must be a 2-letter code, e.g. NL")
    with _db() as conn:
        conn.execute("INSERT OR REPLACE INTO config VALUES ('country', ?)", (json.dumps(code),))
        conn.execute("INSERT OR REPLACE INTO meta VALUES ('country_updated_at', ?)",
                     (str(now_ms()),))

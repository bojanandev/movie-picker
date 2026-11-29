"""Two-way sync between the local SQLite data and the claude.ai artifact's database.

The artifact keeps everything in one collection, `state`, with one document per list:

    ratings-movie, ratings-tv  {"items": {key: {title, rating, u, d}}}
    watchlist                  {"items": {key: {title, media, year, tmdb_id, u, d, info}}}
    services                   {"items": {key: {name, u, d}}}
    settings                   {"country", "u"}
    sync                       {"at", "notes", "counts"}  (written by the sync, read by the page)

`u` is the change time in Unix milliseconds and `d` marks a deletion (a tombstone), so
"deleted on one side" can be told apart from "never existed". For each title the newest
change wins, on either side. Keys are `item_key(media, title)`; a remote item is matched
by its title though, so a key computed differently by the page still lines up.

This module never talks to claude.ai itself. A run is driven from outside (a scheduled
Claude task) in a working folder DIR:

1. read the artifact's `state` collection into DIR/remote/state/*.json and write the
   document versions to DIR/versions.json ({"ratings-movie": 3, ...});
2. `movie-pick sync pull DIR`: apply newer remote changes locally, fetch TMDB/OMDb details
   for the watchlist and download missing posters; lists them in DIR/uploads.json;
3. upload those posters as artifact assets and write DIR/assets.json ({file name: id});
4. `movie-pick sync push DIR`: write DIR/batch.json, the database writes to send
   (one batch, each write pinned to the version read in step 1).
"""
import hashlib
import json
from dataclasses import asdict
from pathlib import Path

from . import store
from .omdb import OmdbClient, OmdbError, Scores
from .tmdb import TmdbClient, TmdbError

COLLECTION = "state"
DETAILS_MAX_AGE_MS = 3 * 24 * 3600 * 1000  # refresh streaming and scores every 3 days
DETAILS_PER_RUN = 40                        # TMDB/OMDb lookups per run at most


def item_key(media: str, title: str) -> str:
    """The page computes the same: SHA-256 of "media|lowercased title", first 16 hex."""
    return hashlib.sha256(f"{media}|{store.key_of(title)}".encode()).hexdigest()[:16]


# --- reading both sides -------------------------------------------------------------
def _read_json(path: Path, default):
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def read_remote(folder: Path) -> dict[str, dict]:
    """The artifact documents saved under DIR/remote/state/<doc>.json."""
    docs = {}
    base = folder / "remote" / COLLECTION
    if base.exists():
        for f in base.glob("*.json"):
            docs[f.stem] = _read_json(f, {})
    return docs


def _remote_items(doc: dict | None, title_field: str, media: str | None = None) -> dict:
    """{(media, match key): (item key, item)} for one remote document."""
    out = {}
    for k, item in ((doc or {}).get("items") or {}).items():
        if not isinstance(item, dict) or not isinstance(item.get(title_field), str):
            continue
        m = media if media is not None else ("tv" if item.get("media") == "tv" else "movie")
        out[(m, store.key_of(item[title_field]))] = (k, item)
    return out


def _tombs(conn, kind: str) -> dict:
    return {(r["media"], r["key"]): r for r in conn.execute(
        "SELECT * FROM tombstones WHERE kind = ?", (kind,))}


def _local(kind: str) -> dict:
    """{(media, match key): entry} with entry = {"u", "alive", "value"} for one kind."""
    out = {}
    with store._db() as conn:
        if kind == "rating":
            for r in conn.execute("SELECT * FROM ratings"):
                out[(r["media"], store.key_of(r["title"]))] = {
                    "u": r["updated_at"], "alive": True,
                    "value": {"title": r["title"], "rating": store.check_rating(r["rating"])}}
        elif kind == "watchlist":
            for r in conn.execute("SELECT * FROM watchlist ORDER BY id"):
                key = (r["media"], store.key_of(r["title"]))
                if key not in out:
                    out[key] = {"u": r["updated_at"], "alive": True,
                                "value": {"title": r["title"], "media": r["media"],
                                          "year": r["year"], "tmdb_id": r["tmdb_id"]}}
        else:
            for r in conn.execute("SELECT * FROM services ORDER BY id"):
                out[("", store.key_of(r["name"]))] = {"u": r["updated_at"], "alive": True,
                                                      "value": {"name": r["name"]}}
        for key, t in _tombs(conn, kind).items():
            if key not in out:
                out[key] = {"u": t["deleted_at"], "alive": False, "value": {}, "title": t["title"]}
    return out


VALUE_FIELDS = {"rating": ("title", "rating"), "watchlist": ("title", "media", "year", "tmdb_id"),
                "service": ("name",)}


def _remote_entry(kind: str, item: dict) -> dict:
    value = {f: item.get(f) for f in VALUE_FIELDS[kind]}
    if kind == "watchlist":
        value["media"] = "tv" if item.get("media") == "tv" else "movie"
    u = item.get("u")
    return {"u": u if isinstance(u, (int, float)) else 0, "alive": not item.get("d"),
            "value": value}


def _same(kind: str, a: dict, b: dict) -> bool:
    if a["alive"] != b["alive"]:
        return False
    if not a["alive"]:
        return True
    if kind == "watchlist":  # the page may not know the year or TMDB id; those don't count
        return store.key_of(a["value"]["title"]) == store.key_of(b["value"]["title"])
    return a["value"] == b["value"]


def _decide(kind: str, local: dict, remote: dict):
    """Yield (match key, local entry or None, remote entry or None, winner) per title."""
    for key in sorted(set(local) | set(remote)):
        lo, re_ = local.get(key), remote.get(key)
        if re_ is None:
            yield key, lo, None, "local"
        elif lo is None:
            yield key, None, re_, "remote"
        elif _same(kind, lo, re_):
            yield key, lo, re_, "same"
        else:
            yield key, lo, re_, "remote" if re_["u"] > lo["u"] else "local"


# --- pull: remote -> local ----------------------------------------------------------
KINDS = (("rating", "title"), ("watchlist", "title"), ("service", "name"))


def _remote_for(kind: str, docs: dict) -> dict:
    if kind == "rating":
        found = {}
        for media in store.MEDIA:
            found.update(_remote_items(docs.get(f"ratings-{media}"), "title", media))
    elif kind == "watchlist":
        found = _remote_items(docs.get("watchlist"), "title")
    else:
        found = _remote_items(docs.get("services"), "name", "")
    return {key: dict(_remote_entry(kind, item), item_key=k) for key, (k, item) in found.items()}


def _apply(conn, kind: str, media: str, entry: dict, title_hint: str) -> None:
    v, when = entry["value"], int(entry["u"])
    title = (v.get("title") or v.get("name") or title_hint or "").strip()
    if not title:
        return
    if kind == "rating":
        if entry["alive"]:
            store._save_rating(conn, media, title, store.check_rating(v["rating"]), when)
        else:
            for r in conn.execute("SELECT title FROM ratings WHERE media = ?", (media,)).fetchall():
                if store.key_of(r["title"]) == store.key_of(title):
                    conn.execute("DELETE FROM ratings WHERE media = ? AND title = ?",
                                 (media, r["title"]))
            store._bury(conn, "rating", media, title, when)
    elif kind == "watchlist":
        rows = [r for r in conn.execute("SELECT * FROM watchlist WHERE media = ?", (media,))
                if store.key_of(r["title"]) == store.key_of(title)]
        if entry["alive"]:
            year = v.get("year") if isinstance(v.get("year"), int) else None
            tmdb_id = v.get("tmdb_id") if isinstance(v.get("tmdb_id"), int) else None
            if rows:
                conn.execute("UPDATE watchlist SET year = COALESCE(?, year), "
                             "tmdb_id = COALESCE(?, tmdb_id), updated_at = ? WHERE id = ?",
                             (year, tmdb_id, when, rows[0]["id"]))
            else:
                conn.execute("INSERT INTO watchlist (media, title, year, tmdb_id, updated_at) "
                             "VALUES (?, ?, ?, ?, ?)", (media, title, year, tmdb_id, when))
            store._alive(conn, "watchlist", media, title)
        else:
            conn.executemany("DELETE FROM watchlist WHERE id = ?", [(r["id"],) for r in rows])
            store._bury(conn, "watchlist", media, title, when)
    else:
        if entry["alive"]:
            conn.execute("INSERT INTO services (name, updated_at) VALUES (?, ?) "
                         "ON CONFLICT (name) DO UPDATE SET updated_at = excluded.updated_at",
                         (title, when))
            store._alive(conn, "service", "", title)
        else:
            conn.execute("DELETE FROM services WHERE name = ?", (title,))
            store._bury(conn, "service", "", title, when)


def _local_country() -> tuple[str | None, int]:
    with store._db() as conn:
        row = conn.execute("SELECT value FROM meta WHERE key = 'country_updated_at'").fetchone()
    return store.get_country(), int(row["value"]) if row else 0


def pull(folder: Path, tmdb_for=None, omdb_client=None, download=None,
         details: bool = True) -> dict:
    """Apply remote changes that are newer than the local ones. Then (details=True) fetch
    TMDB/OMDb details for watchlist items and download posters that have no asset yet.
    Returns counts and notes; writes DIR/uploads.json."""
    folder = Path(folder)
    docs = read_remote(folder)
    counts = {"pulled": 0}
    with store._db() as conn:
        pass  # make sure the database exists and is upgraded before reading it
    for kind, _field in KINDS:
        local, remote = _local(kind), _remote_for(kind, docs)
        with store._db() as conn:
            for (media, key), lo, re_, winner in _decide(kind, local, remote):
                if winner == "remote":
                    _apply(conn, kind, media, re_, (lo or {}).get("title", key))
                    counts["pulled"] += 1
    settings = docs.get("settings") or {}
    country, cu = _local_country()
    if isinstance(settings.get("country"), str) and (settings.get("u") or 0) > cu \
            and settings["country"] != country:
        try:
            store.set_country(settings["country"])
            with store._db() as conn:
                conn.execute("INSERT OR REPLACE INTO meta VALUES ('country_updated_at', ?)",
                             (str(int(settings["u"])),))
            counts["pulled"] += 1
        except ValueError:
            pass
    notes = []
    uploads = []
    if details:
        notes, uploads = refresh_details(folder, tmdb_for, omdb_client, download)
    (folder / "uploads.json").write_text(json.dumps(uploads, indent=1), encoding="utf-8")
    return {"counts": counts, "notes": notes, "uploads": uploads}


# --- watchlist details (TMDB/OMDb, never the model) ---------------------------------
def _info_row(conn, media, title):
    return conn.execute("SELECT * FROM sync_info WHERE media = ? AND key = ?",
                        (media, store.key_of(title))).fetchone()


def _poster_file(media: str, tmdb_id: int) -> str:
    return f"{media}-{int(tmdb_id)}.jpg"


def refresh_details(folder: Path, tmdb_for=None, omdb_client=None, download=None):
    """Look up watchlist items whose details are missing or older than 3 days."""
    country = store.get_country() or "US"
    notes, lookups = [], 0
    try:
        clients = {}

        def tmdb(media):
            if tmdb_for is not None:
                return tmdb_for(media)
            if media not in clients:
                clients[media] = TmdbClient(media=media)
            return clients[media]

        omdb = omdb_client
        if omdb is None:
            try:
                omdb = OmdbClient()
            except OmdbError:
                omdb = None
        now = store.now_ms()
        for item in store.get_watchlist():
            media = store.item_media(item)
            with store._db() as conn:
                row = _info_row(conn, media, item["title"])
            if row is not None and now - row["checked_at"] < DETAILS_MAX_AGE_MS:
                continue
            if lookups >= DETAILS_PER_RUN:
                notes.append("More watchlist details are left for the next run.")
                break
            lookups += 1
            client = tmdb(media)
            try:
                tmdb_id = item.get("tmdb_id") or (row["tmdb_id"] if row else None)
                movie = None
                if tmdb_id is None:
                    movie = (client.find_movie(item["title"], item.get("year"), exact=False)
                             or client.find_movie(item["title"], None, exact=False))
                    if movie is None:
                        notes.append(f"'{item['title']}' was not found on TMDB.")
                        _save_info(media, item["title"], None, {"missing": True}, now)
                        continue
                    tmdb_id = movie.id
                providers, imdb_id, info = client.details_full(tmdb_id, country)
            except TmdbError as e:
                notes.append(f"'{item['title']}': {e}")
                continue
            scores = Scores()
            if omdb is not None and imdb_id:
                try:
                    scores = omdb.get_scores(imdb_id)
                except OmdbError as e:
                    notes.append(f"Scores unavailable: {e}")
                    omdb = None
            data = asdict(info)
            data.pop("backdrop", None)
            data.update(providers=providers, imdb=scores.imdb, rt=scores.rt, imdb_id=imdb_id,
                        url=f"https://www.themoviedb.org/{media}/{int(tmdb_id)}",
                        year=movie.year if movie else item.get("year"), country=country)
            _save_info(media, item["title"], tmdb_id, data, now)
    except TmdbError as e:  # e.g. no TMDB credentials: keep the sync going without details
        notes.append(f"Watchlist details skipped: {e}")
    return notes, _download_posters(Path(folder), download)


def _save_info(media, title, tmdb_id, data, when):
    with store._db() as conn:
        conn.execute("INSERT OR REPLACE INTO sync_info VALUES (?, ?, ?, ?, ?)",
                     (media, store.key_of(title), tmdb_id, json.dumps(data), when))


def _default_download(url: str) -> bytes:
    import httpx
    resp = httpx.get(url, timeout=15.0)
    resp.raise_for_status()
    return resp.content


def _download_posters(folder: Path, download=None) -> list[str]:
    """Posters for watchlist items that have no artifact asset yet, saved in DIR/posters."""
    download = download or _default_download
    with store._db() as conn:
        assets = {r["file"] for r in conn.execute("SELECT file FROM sync_assets")}
        rows = conn.execute("SELECT * FROM sync_info WHERE tmdb_id IS NOT NULL").fetchall()
    live = {(store.item_media(i), store.key_of(i["title"])) for i in store.get_watchlist()}
    out = []
    for r in rows:
        poster = json.loads(r["info"]).get("poster")
        name = _poster_file(r["media"], r["tmdb_id"])
        if (r["media"], r["key"]) not in live or not poster or name in assets:
            continue
        target = folder / "posters" / name
        if not target.exists():
            try:
                content = download(poster)
            except Exception:  # a missing poster is not worth failing the sync for
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
        out.append(str(target.resolve()))
    return out


# --- push: local -> remote ----------------------------------------------------------
def record_assets(mapping: dict) -> int:
    """Save {poster file name or path: asset id} from the upload step."""
    with store._db() as conn:
        for name, asset_id in mapping.items():
            if isinstance(asset_id, str) and asset_id:
                conn.execute("INSERT OR REPLACE INTO sync_assets VALUES (?, ?)",
                             (Path(name).name, asset_id))
    return len(mapping)


def _info_for_push(conn, assets, media, title):
    row = _info_row(conn, media, title)
    if row is None:
        return None
    info = json.loads(row["info"])
    poster = assets.get(_poster_file(media, row["tmdb_id"])) if row["tmdb_id"] else None
    fields = ("overview", "genres", "runtime", "seasons", "directors", "cast", "certification",
              "certification_country", "trailer", "providers", "imdb", "rt", "url", "country",
              "missing")
    out = {f: info.get(f) for f in fields}
    out.update(poster=poster, tmdb_id=row["tmdb_id"], checked=row["checked_at"])
    return out


def _item_for_push(kind, entry, conn=None, assets=None, media=None, title_hint=""):
    if not entry["alive"]:
        title = entry.get("title") or title_hint
        field = "name" if kind == "service" else "title"
        item = {field: title, "u": int(entry["u"]), "d": True}
        if kind == "watchlist":
            item.update(media=media, info=None)
        return item
    item = dict(entry["value"], u=int(entry["u"]), d=False)
    if kind == "watchlist":
        info = _info_for_push(conn, assets, media, item["title"])
        item["info"] = info
        if info and info.get("tmdb_id") and not item.get("tmdb_id"):
            item["tmdb_id"] = info["tmdb_id"]
    return item


def plan(folder: Path) -> dict[str, dict]:
    """{doc id: {"exists": bool, "items": {...}}} with what the artifact is missing."""
    docs = read_remote(Path(folder))
    out: dict[str, dict] = {}
    with store._db() as conn:
        assets = {r["file"]: r["asset_id"] for r in conn.execute("SELECT * FROM sync_assets")}
        for kind, _field in KINDS:
            local, remote = _local(kind), _remote_for(kind, docs)
            for (media, key), lo, re_, winner in _decide(kind, local, remote):
                doc = {"rating": f"ratings-{media}", "service": "services"}.get(kind, "watchlist")
                item = None
                if winner == "local" and (lo["alive"] or re_ is not None):
                    item = _item_for_push(kind, lo, conn, assets, media,
                                          (re_ or {}).get("value", {}).get("title") or key)
                elif kind == "watchlist" and lo is not None and lo["alive"]:
                    # details or poster changed since the page last saw them
                    remote_item = (docs.get("watchlist") or {}).get("items", {}).get(
                        re_["item_key"], {}) if re_ else {}
                    fresh = _info_for_push(conn, assets, media, lo["value"]["title"])
                    if fresh is not None and fresh != remote_item.get("info"):
                        item = _item_for_push(kind, lo, conn, assets, media)
                if item is None:
                    continue
                k = re_["item_key"] if re_ is not None else item_key(media, item.get(
                    "title") or item.get("name"))
                out.setdefault(doc, {"exists": doc in docs, "items": {}})["items"][k] = item
    country, cu = _local_country()
    settings = docs.get("settings") or {}
    if country and (cu > (settings.get("u") or 0) or "settings" not in docs) \
            and settings.get("country") != country:
        out["settings"] = {"exists": "settings" in docs, "data": {"country": country, "u": cu}}
    for media in store.MEDIA:  # the page expects every document to exist
        for doc in (f"ratings-{media}", "watchlist", "services"):
            if doc not in docs and doc not in out:
                out[doc] = {"exists": False, "items": {}}
    return out


def push(folder: Path, notes: list[str] | None = None) -> dict:
    """Write DIR/push/<doc>.json and DIR/batch.json (the `writes` for one database batch)."""
    folder = Path(folder)
    versions = _read_json(folder / "versions.json", {})
    changes = plan(folder)
    push_dir = folder / "push"
    push_dir.mkdir(parents=True, exist_ok=True)
    for old in push_dir.glob("*.json"):
        old.unlink()
    writes, counts = [], {}
    for doc, change in sorted(changes.items()):
        body = change.get("data") or {"items": change["items"]}
        counts[doc] = len(change.get("items", {})) if "items" in change else 1
        path = push_dir / f"{doc}.json"
        path.write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")
        write = {"op": "update" if change["exists"] else "set", "collection": COLLECTION,
                 "doc_id": doc, "file_path": str(path.resolve())}
        if change["exists"]:
            if doc not in versions:
                raise ValueError(f"versions.json has no version for '{doc}'")
            write["if_version"] = int(versions[doc])
        writes.append(write)
    status = {"at": store.now_ms(), "counts": counts, "notes": notes or []}
    path = push_dir / "sync.json"
    path.write_text(json.dumps(status, ensure_ascii=False), encoding="utf-8")
    write = {"op": "set", "collection": COLLECTION, "doc_id": "sync", "file_path": str(path.resolve())}
    if "sync" in versions:
        write["if_version"] = int(versions["sync"])
    writes.append(write)
    (folder / "batch.json").write_text(json.dumps(writes, indent=1), encoding="utf-8")
    return {"writes": writes, "counts": counts}

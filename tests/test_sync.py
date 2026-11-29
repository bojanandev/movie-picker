import hashlib
import json

import pytest

from movie_pick import cli, store, sync
from movie_pick.omdb import Scores
from movie_pick.tmdb import Info, Movie


def write_remote(folder, docs, versions=None):
    base = folder / "remote" / "state"
    base.mkdir(parents=True, exist_ok=True)
    for name, body in docs.items():
        (base / f"{name}.json").write_text(json.dumps(body), encoding="utf-8")
    (folder / "versions.json").write_text(
        json.dumps(versions or {name: 1 for name in docs}), encoding="utf-8")


def batch(folder):
    return {w["doc_id"]: (w, json.loads(open(w["file_path"], encoding="utf-8").read()))
            for w in json.loads((folder / "batch.json").read_text(encoding="utf-8"))}


def test_item_key_matches_the_page():
    expected = hashlib.sha256("movie|heat".encode()).hexdigest()[:16]
    assert sync.item_key("movie", "  Heat ") == expected


def test_old_rows_get_time_zero_and_new_writes_get_a_time():
    store.set_rating("Heat", 5)
    with store._db() as conn:
        u = conn.execute("SELECT updated_at FROM ratings").fetchone()[0]
    assert u > 1_700_000_000_000


def test_first_push_creates_every_document(tmp_path):
    store.set_rating("Heat", 4.5)
    store.set_rating("The Wire", 5, "tv")
    store.add_to_watchlist("Memento", 2000)
    store.add_service("Netflix")
    store.set_country("de")
    result = sync.push(tmp_path)
    writes = batch(tmp_path)
    assert set(writes) == {"ratings-movie", "ratings-tv", "watchlist", "services", "settings", "sync"}
    w, body = writes["ratings-movie"]
    assert w["op"] == "set" and "if_version" not in w
    item = body["items"][sync.item_key("movie", "Heat")]
    assert item["title"] == "Heat" and item["rating"] == 4.5 and item["d"] is False
    assert writes["settings"][1]["country"] == "DE"
    assert writes["services"][1]["items"][sync.item_key("", "Netflix")]["name"] == "Netflix"
    wl = writes["watchlist"][1]["items"][sync.item_key("movie", "Memento")]
    assert wl["year"] == 2000 and wl["media"] == "movie"
    assert result["counts"]["ratings-movie"] == 1


def test_push_of_an_existing_document_is_pinned_and_sends_only_changes(tmp_path):
    store.set_rating("Heat", 4)
    store.set_rating("Alien", 3)
    with store._db() as conn:
        heat_u = conn.execute("SELECT updated_at FROM ratings WHERE title='Heat'").fetchone()[0]
    write_remote(tmp_path, {"ratings-movie": {"items": {
        "k1": {"title": "Heat", "rating": 4, "u": heat_u, "d": False}}},
        "ratings-tv": {"items": {}}, "watchlist": {"items": {}}, "services": {"items": {}},
        "sync": {}}, {"ratings-movie": 7, "ratings-tv": 2, "watchlist": 2, "services": 2, "sync": 4})
    sync.push(tmp_path)
    writes = batch(tmp_path)
    w, body = writes["ratings-movie"]
    assert w["op"] == "update" and w["if_version"] == 7
    assert [i["title"] for i in body["items"].values()] == ["Alien"]
    assert "ratings-tv" not in writes  # nothing changed there
    assert writes["sync"][0]["if_version"] == 4


def test_pull_applies_newer_remote_changes_and_keeps_newer_local_ones(tmp_path):
    store.set_rating("Heat", 3)        # older than the remote change below
    store.set_rating("Alien", 4)
    now = store.now_ms()
    write_remote(tmp_path, {"ratings-movie": {"items": {
        "a": {"title": "Heat", "rating": 5, "u": now + 1000, "d": False},
        "b": {"title": "alien", "rating": 1, "u": 5, "d": False},       # older than local
        "c": {"title": "Up", "rating": 3.5, "u": now, "d": False}}}})  # new on the page
    sync.pull(tmp_path, details=False)
    assert store.get_ratings() == {"Heat": 5, "Alien": 4, "Up": 3.5}
    sync.push(tmp_path)
    items = batch(tmp_path)["ratings-movie"][1]["items"]
    assert list(items) == ["b"]  # the remote key is reused for the same title
    assert items["b"]["rating"] == 4 and items["b"]["title"] == "Alien"


def test_deletions_travel_both_ways(tmp_path):
    store.set_rating("Heat", 3)
    store.set_rating("Alien", 4)
    store.remove_rating("Alien")
    now = store.now_ms()
    write_remote(tmp_path, {"ratings-movie": {"items": {
        "h": {"title": "Heat", "rating": 3, "u": now + 5000, "d": True},
        "a": {"title": "Alien", "rating": 4, "u": 1, "d": False}}}})
    sync.pull(tmp_path, details=False)
    assert store.get_ratings() == {}
    sync.push(tmp_path)
    items = batch(tmp_path)["ratings-movie"][1]["items"]
    assert items == {"a": {"title": "Alien", "u": items["a"]["u"], "d": True}}
    store.set_rating("Heat", 2)  # rating again after the deletion revives it
    with store._db() as conn:
        assert conn.execute("SELECT count(*) FROM tombstones WHERE kind='rating' "
                            "AND key='heat'").fetchone()[0] == 0


def test_local_tombstone_without_remote_item_is_not_pushed(tmp_path):
    store.set_rating("Alien", 4)
    store.remove_rating("Alien")
    write_remote(tmp_path, {"ratings-movie": {"items": {}}})
    sync.push(tmp_path)
    assert "ratings-movie" not in batch(tmp_path)


def test_mark_watched_leaves_a_watchlist_tombstone(tmp_path):
    store.add_to_watchlist("Memento", 2000)
    store.mark_watched("Memento", 4.5)
    write_remote(tmp_path, {"watchlist": {"items": {
        "m": {"title": "Memento", "media": "movie", "year": 2000, "u": 1, "d": False}}}})
    sync.push(tmp_path)
    items = batch(tmp_path)["watchlist"][1]["items"]
    assert items["m"]["d"] is True
    assert store.get_ratings() == {"Memento": 4.5}


class FakeTmdb:
    def __init__(self):
        self.calls = 0

    def find_movie(self, title, year=None, exact=True):
        return Movie(77, title, 2000)

    def details_full(self, movie_id, country):
        self.calls += 1
        return (["Netflix"], "tt0209144",
                Info(poster="https://image.tmdb.org/t/p/w342/abc.jpg", overview="Memory loss.",
                     genres=["Thriller"], runtime=113, directors=["Christopher Nolan"]))


class FakeOmdb:
    def get_scores(self, imdb_id):
        return Scores(imdb=8.4, rt=93)


def test_page_watchlist_addition_gets_details_and_poster(tmp_path):
    now = store.now_ms()
    write_remote(tmp_path, {"watchlist": {"items": {
        "x": {"title": "Memento", "media": "movie", "year": 2000, "u": now, "d": False}}}})
    tmdb = FakeTmdb()
    result = sync.pull(tmp_path, tmdb_for=lambda media: tmdb, omdb_client=FakeOmdb(),
                       download=lambda url: b"jpg")
    assert store.get_watchlist() == [{"title": "Memento", "year": 2000}]
    assert result["uploads"] and result["uploads"][0].endswith("movie-77.jpg")
    assert json.loads((tmp_path / "uploads.json").read_text()) == result["uploads"]

    (tmp_path / "assets.json").write_text(json.dumps({result["uploads"][0]: "f" * 32}))
    assert cli.main(["sync", "assets", str(tmp_path)]) == 0
    sync.push(tmp_path)
    item = batch(tmp_path)["watchlist"][1]["items"]["x"]
    info = item["info"]
    assert info["poster"] == "f" * 32 and info["imdb"] == 8.4 and info["rt"] == 93
    assert info["providers"] == ["Netflix"] and info["directors"] == ["Christopher Nolan"]
    assert item["tmdb_id"] == 77 and item["u"] == now

    # details are cached for three days, and an uploaded poster is not offered again
    again = sync.pull(tmp_path, tmdb_for=lambda media: tmdb, omdb_client=FakeOmdb(),
                      download=lambda url: b"jpg")
    assert tmdb.calls == 1 and again["uploads"] == []


def test_services_and_country_from_the_page(tmp_path):
    store.add_service("HBO")
    store.set_country("US")
    later = store.now_ms() + 10_000
    write_remote(tmp_path, {"services": {"items": {
        "h": {"name": "HBO", "u": later, "d": True},
        "n": {"name": "Netflix", "u": later, "d": False}}},
        "settings": {"country": "DE", "u": later}})
    sync.pull(tmp_path, details=False)
    assert store.get_services() == ["Netflix"]
    assert store.get_country() == "DE"
    sync.push(tmp_path)
    assert {"services", "settings"}.isdisjoint(batch(tmp_path))


def test_push_needs_versions_for_existing_documents(tmp_path):
    store.set_rating("Heat", 4)
    write_remote(tmp_path, {"ratings-movie": {"items": {}}}, versions={"other": 1})
    with pytest.raises(ValueError, match="versions.json"):
        sync.push(tmp_path)


def test_cli_pull_and_push(tmp_path, capsys):
    store.set_rating("Heat", 4)
    assert cli.main(["sync", "pull", str(tmp_path), "--no-details"]) == 0
    assert cli.main(["sync", "push", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "Applied 0 change(s)" in out and "ratings-movie: 1 change(s)" in out
    assert (tmp_path / "batch.json").exists()

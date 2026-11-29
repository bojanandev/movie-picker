import json
import sqlite3

import httpx
import pytest

from movie_pick import cli, importer, pipeline, store
from movie_pick.tmdb import Info, Movie, TmdbClient
from movie_pick.web import create_app

LETTERBOXD = (
    "﻿Date,Name,Year,Letterboxd URI,Rating\n"
    "2024-01-01,Inception,2010,https://boxd.it/a,4.5\n"
    "2024-01-02,Cats,2019,https://boxd.it/b,0.5\n"
    "2024-01-03,\"Crouching Tiger, Hidden Dragon\",2000,https://boxd.it/c,3.5\n"
    "2024-01-04,Unrated,2001,https://boxd.it/d,\n"
)
IMDB = (
    "Const,Your Rating,Date Rated,Title,Original Title,URL,Title Type,IMDb Rating,Year\n"
    "tt1,10,2024-01-01,Heat,Heat,u,Movie,8.3,1995\n"
    "tt2,7,2024-01-01,The Wire,The Wire,u,TV Series,9.3,2002\n"
    "tt3,1,2024-01-01,Bad,Bad,u,movie,2.0,2001\n"
    "tt4,8,2024-01-01,Some Episode,x,u,TV Episode,8.0,2010\n"
    "tt5,6,2024-01-01,Chernobyl,x,u,tvMiniSeries,9.3,2019\n"
)


# ---- importer ----
@pytest.mark.parametrize("points,expected", [(1, 0.5), (2, 1), (3, 1.5), (5, 2.5), (6, 3),
                                             (7, 3.5), (8, 4), (9, 4.5), (10, 5)])
def test_stars_halves_imdb_points(points, expected):
    assert importer.stars(points) == expected
    assert type(importer.stars(points)) is (int if expected == int(expected) else float)


def test_parse_letterboxd():
    p = importer.parse(LETTERBOXD)
    assert p.source == "letterboxd" and p.skipped == 1
    assert [(r.title, r.year, r.rating, r.media) for r in p.rows] == [
        ("Inception", 2010, 4.5, "movie"), ("Cats", 2019, 0.5, "movie"),
        ("Crouching Tiger, Hidden Dragon", 2000, 3.5, "movie")]
    assert p.rows[0].original == "4.5"


def test_parse_imdb_keeps_movies_and_series_only():
    p = importer.parse(IMDB)
    assert p.source == "imdb" and p.skipped == 1  # the episode
    assert [(r.title, r.rating, r.media) for r in p.rows] == [
        ("Heat", 5, "movie"), ("The Wire", 3.5, "tv"), ("Bad", 0.5, "movie"), ("Chernobyl", 3, "tv")]
    assert p.rows[0].original == "10/10"


def test_parse_duplicate_title_later_row_wins():
    text = LETTERBOXD.splitlines()[0] + "\n2020,Dune,1984,u,2\n2021,Dune,2021,u,5\n"
    rows = importer.parse(text).rows
    assert [(r.title, r.year, r.rating) for r in rows] == [("Dune", 2021, 5)]


def test_parse_rejects_other_csv():
    with pytest.raises(ValueError, match="Not a Letterboxd"):
        importer.parse("a,b\n1,2\n")


# ---- store ----
def test_import_ratings_keeps_or_overwrites():
    store.set_rating("Inception", 3)
    counts = store.import_ratings([("inception", 5), ("Heat", 4)])
    assert counts == {"added": 1, "updated": 0, "kept": 1}
    assert store.get_ratings() == {"Inception": 3, "Heat": 4}

    counts = store.import_ratings([("INCEPTION", 5), ("Heat", 4)], overwrite=True)
    assert counts == {"added": 0, "updated": 1, "kept": 1}
    assert store.get_ratings() == {"Inception": 5, "Heat": 4}


def test_import_ratings_invalid_row_saves_nothing():
    with pytest.raises(ValueError):
        store.import_ratings([("Heat", 4), ("Bad", 9)])
    assert store.get_ratings() == {}


def test_skips_roundtrip_per_media():
    store.add_skip("Cats")
    store.add_skip("Cats")
    store.add_skip("Friends", "tv")
    assert store.get_skips() == ["Cats"] and store.get_skips("tv") == ["Friends"]
    assert store.remove_skip("Cats") is True and store.get_skips() == []


OLD_SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE ratings (
    media  TEXT NOT NULL CHECK (media IN ('movie', 'tv')),
    title  TEXT NOT NULL,
    rating INTEGER NOT NULL CHECK (rating BETWEEN 1 AND 5),
    PRIMARY KEY (media, title)
);
INSERT INTO meta VALUES ('schema_version', '1');
INSERT INTO ratings VALUES ('movie', 'Heat', 5);
INSERT INTO ratings VALUES ('tv', 'The Wire', 4);
"""


def test_older_database_is_upgraded_with_backup():
    path = store.db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)  # whole stars only, and no rate_skips table yet
    conn.executescript(OLD_SCHEMA)
    conn.close()
    store._schema_checked.discard(str(path))

    store.set_rating("Up", 3.5)
    store.add_skip("Cats")
    assert store.get_ratings() == {"Heat": 5, "Up": 3.5}
    assert store.get_ratings("tv") == {"The Wire": 4}
    assert store.get_skips() == ["Cats"]
    backup = path.with_name(path.name + ".before-half-stars")
    old = sqlite3.connect(backup)
    assert old.execute("SELECT count(*) FROM ratings").fetchone()[0] == 2
    old.close()
    conn = sqlite3.connect(path)
    assert conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()[0] == "3"
    with pytest.raises(sqlite3.IntegrityError):  # the database itself rejects 3.3
        conn.execute("INSERT INTO ratings (media, title, rating) VALUES ('movie', 'X', 3.3)")
    conn.close()


@pytest.mark.parametrize("value,expected", [(4, 4), ("4", 4), (3.5, 3.5), ("0.5", 0.5), (5.0, 5)])
def test_check_rating_accepts_half_stars(value, expected):
    result = store.check_rating(value)
    assert result == expected and type(result) is type(expected)


@pytest.mark.parametrize("value", [0, 0.25, 3.3, 5.5, "abc", None, True, "nan", "inf"])
def test_check_rating_rejects(value):
    with pytest.raises(ValueError):
        store.check_rating(value)


def test_half_stars_through_cli_and_web(capsys):
    assert cli.main(["rate", "Heat", "3.5"]) == 0
    assert "Heat = 3.5/5" in capsys.readouterr().out
    assert cli.main(["rate", "Heat", "3.3"]) == 2
    web = create_app().test_client()
    assert post(web, "/api/rate", {"title": "Up", "rating": "4.5"}).status_code == 200
    assert post(web, "/api/rate", {"title": "Up", "rating": 4.2}).status_code == 400
    assert web.get("/api/state").get_json()["ratings"] == {"Heat": 3.5, "Up": 4.5}
    store.add_to_watchlist("Jaws")
    assert post(web, "/api/watchlist/watched", {"title": "Jaws", "rating": 2.5}).status_code == 200
    assert store.get_ratings()["Jaws"] == 2.5


# ---- tmdb + pipeline ----
def test_well_known_parses_list(monkeypatch):
    seen = {}

    def handler(request):
        seen.update(path=request.url.path, params=dict(request.url.params))
        return httpx.Response(200, json={"results": [
            {"id": 1, "title": "A", "release_date": "2001-02-03", "poster_path": "/p.jpg",
             "overview": "Plot"},
            {"id": 2, "title": "B", "poster_path": "javascript:x"}, {"id": 3}]})
    monkeypatch.setenv("TMDB_READ_TOKEN", "t")
    c = TmdbClient(httpx.Client(base_url="https://x", transport=httpx.MockTransport(handler)))
    items = c.well_known(2)
    assert seen["path"] == "/discover/movie"
    assert seen["params"]["sort_by"] == "vote_count.desc" and seen["params"]["page"] == "2"
    assert [m for m, _ in items] == [Movie(1, "A", 2001), Movie(2, "B", None)]
    assert items[0][1].poster == "https://image.tmdb.org/t/p/w342/p.jpg"
    assert items[0][1].overview == "Plot" and items[1][1].poster is None


class FakeTmdb:
    def __init__(self, pages):
        self.pages, self.asked = pages, []

    def well_known(self, page):
        self.asked.append(page)
        return [(Movie(i, t, 2000), Info()) for i, t in enumerate(self.pages.get(page, []))]


def test_rate_queue_skips_excluded_and_pages_on():
    fake = FakeTmdb({1: ["Heat", "the matrix!", "Alien"], 2: ["Alien", "Up"], 3: ["Jaws"]})
    cards, nxt = pipeline.rate_queue(["heat", "The Matrix"], want=2, tmdb_client=fake)
    assert [m.title for m, _ in cards] == ["Alien", "Up"] and nxt == 3
    cards, nxt = pipeline.rate_queue([], page=3, want=5, tmdb_client=fake)
    assert [m.title for m, _ in cards] == ["Jaws"] and nxt is None  # page 4 is empty


def test_rate_queue_rejects_bad_page():
    with pytest.raises(ValueError):
        pipeline.rate_queue([], page=0, tmdb_client=FakeTmdb({}))


# ---- web ----
@pytest.fixture
def client():
    return create_app().test_client()


def post(client, path, body, method="post"):
    return getattr(client, method)(path, data=json.dumps(body), content_type="application/json")


def test_web_queue_excludes_rated_skipped_watchlisted(client, monkeypatch):
    captured = {}

    def fake_queue(exclude, page, media="movie"):
        captured.update(exclude=set(exclude), page=page, media=media)
        return [(Movie(5, "Up", 2009), Info(poster="https://image.tmdb.org/t/p/w342/u.jpg",
                                            overview="Balloons"))], 2
    monkeypatch.setattr(pipeline, "rate_queue", fake_queue)
    store.set_rating("Heat", 5)
    store.add_skip("Cats")
    store.add_to_watchlist("Alien")
    store.set_rating("The Wire", 5, "tv")
    body = client.get("/api/rate/queue?page=3").get_json()
    assert captured == {"exclude": {"Heat", "Cats", "Alien"}, "page": 3, "media": "movie"}
    assert body["next_page"] == 2
    assert body["cards"] == [{"title": "Up", "year": 2009, "id": 5, "media": "movie",
                              "tmdb_url": "https://www.themoviedb.org/movie/5",
                              "poster": "https://image.tmdb.org/t/p/w342/u.jpg",
                              "overview": "Balloons"}]
    assert client.get("/api/rate/queue?media=book").status_code == 400


def test_web_skip_and_undo(client):
    assert post(client, "/api/rate/skip", {"title": "Cats", "media": "tv"}).status_code == 200
    assert store.get_skips("tv") == ["Cats"]
    assert post(client, "/api/rate/skip", {"title": "Cats", "media": "tv"},
                "delete").get_json() == {"removed": True}
    assert client.post("/api/rate/skip", data="title=x").status_code == 415


def test_web_import_preview_then_apply(client):
    store.set_rating("Heat", 2)
    prev = post(client, "/api/import/preview", {"csv": IMDB}).get_json()
    assert prev["source"] == "imdb" and prev["skipped"] == 1
    heat = next(r for r in prev["rows"] if r["title"] == "Heat")
    assert heat == {"title": "Heat", "year": 1995, "media": "movie", "rating": 5,
                    "original": "10/10", "current": 2}
    assert store.get_ratings() == {"Heat": 2}  # preview saves nothing

    res = post(client, "/api/import", {"csv": IMDB}).get_json()
    assert res["movie"] == {"added": 1, "updated": 0, "kept": 1}
    assert res["tv"] == {"added": 2, "updated": 0, "kept": 0}
    assert store.get_ratings() == {"Heat": 2, "Bad": 0.5}
    assert store.get_ratings("tv") == {"The Wire": 3.5, "Chernobyl": 3}

    res = post(client, "/api/import", {"csv": IMDB, "overwrite": True}).get_json()
    assert res["movie"]["updated"] == 1 and store.get_ratings()["Heat"] == 5


def test_web_import_bad_file(client):
    res = post(client, "/api/import/preview", {"csv": "x,y\n1,2\n"})
    assert res.status_code == 400 and "Letterboxd" in res.get_json()["error"]


# ---- cli ----
def test_cli_import_dry_run_then_real(tmp_path, capsys):
    f = tmp_path / "ratings.csv"
    f.write_text(LETTERBOXD, encoding="utf-8")
    assert cli.main(["import", str(f), "--dry-run"]) == 0
    assert store.get_ratings() == {}
    assert "3 new, 0 already rated" in capsys.readouterr().out
    assert cli.main(["import", str(f)]) == 0
    out = capsys.readouterr().out
    assert "Letterboxd export: 3 rated title(s), 1 row(s) skipped." in out
    assert "Movies: 3 added, 0 updated, 0 kept" in out
    assert store.get_ratings()["Inception"] == 4.5


def test_cli_import_errors(tmp_path, capsys):
    assert cli.main(["import", str(tmp_path / "missing.csv")]) == 2
    bad = tmp_path / "bad.csv"
    bad.write_text("a,b\n", encoding="utf-8")
    assert cli.main(["import", str(bad)]) == 2
    assert "Not a Letterboxd" in capsys.readouterr().err


def test_cli_quickrate(monkeypatch, capsys):
    def fake_queue(exclude, page, media="movie"):
        return [(Movie(1, "Heat", 1995), Info()), (Movie(2, "Cats", 2019), Info()),
                (Movie(3, "Up", 2009), Info()), (Movie(4, "Jaws", 1975), Info())], 2
    monkeypatch.setattr(pipeline, "rate_queue", fake_queue)
    answers = iter(["5", "s", "x", "3,5", "q"])
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))
    assert cli.main(["quickrate"]) == 0
    assert store.get_ratings() == {"Heat": 5, "Up": 3.5}
    assert store.get_skips() == ["Cats"]
    out = capsys.readouterr().out
    assert "Type a rating from 0.5 to 5, s or q." in out and "Rated 2 title(s)." in out

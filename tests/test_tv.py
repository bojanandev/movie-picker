"""TV shows: TMDB /tv endpoints, separate ratings, watchlist media, CLI --tv and web media."""
import json
from types import SimpleNamespace

import httpx
import pytest

from movie_pick import cli, pipeline, prompts, recommender, store
from movie_pick.omdb import Scores
from movie_pick.tmdb import Movie, TmdbClient
from movie_pick.web import create_app


@pytest.fixture(autouse=True)
def tmp_data(tmp_path, monkeypatch):
    monkeypatch.setenv("MOVIE_PICK_DATA", str(tmp_path))


def tv_client(handler, monkeypatch):
    monkeypatch.setenv("TMDB_READ_TOKEN", "t")
    http = httpx.Client(base_url="https://x", transport=httpx.MockTransport(handler))
    return TmdbClient(http, media="tv")


# ---- tmdb ----
def test_tv_search_uses_tv_endpoint_and_fields(monkeypatch):
    paths = []

    def handler(request):
        paths.append(request.url.path)
        return httpx.Response(200, json={"results": [
            {"id": 1396, "name": "Breaking Bad", "original_name": "Breaking Bad",
             "first_air_date": "2008-01-20"}]})

    c = tv_client(handler, monkeypatch)
    show = c.find_movie("breaking bad", 2008)
    assert show == Movie(1396, "Breaking Bad", 2008, "tv")
    assert show.url == "https://www.themoviedb.org/tv/1396"
    assert paths == ["/search/tv"]
    assert c.find_movie("Breaking Bad", 2015) is None  # year too far off


def test_tv_recommendations_and_details(monkeypatch):
    def handler(request):
        if request.url.path.endswith("/recommendations"):
            return httpx.Response(200, json={"results": [
                {"id": 2, "name": "Better Call Saul", "first_air_date": "2015-02-08"}, {"id": 3}]})
        assert request.url.path == "/tv/1396"
        return httpx.Response(200, json={
            "external_ids": {"imdb_id": "tt0903747"},
            "watch/providers": {"results": {"NL": {"flatrate": [{"provider_name": "Netflix"}]}}}})

    c = tv_client(handler, monkeypatch)
    assert c.recommendations(1396) == [Movie(2, "Better Call Saul", 2015, "tv")]
    assert c.details(1396, "nl") == (["Netflix"], "tt0903747")


def test_bad_media_rejected(monkeypatch):
    monkeypatch.setenv("TMDB_READ_TOKEN", "t")
    with pytest.raises(ValueError):
        TmdbClient(media="anime")


# ---- prompts / recommender ----
def test_tv_prompt_asks_for_shows_and_shows_movie_taste():
    calls = []

    def create(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(
            type="text", text=json.dumps({"picks": [
                {"title": "The Wire", "year": 2002, "reason": "r"},
                {"title": "Dark", "year": 2017, "reason": "r"}]}))])

    client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(create=create)))
    picks = recommender.suggest("slow-burn crime", {"The Wire": 5}, client=client,
                                media="tv", other_ratings={"Heat": 4})
    assert [p.title for p in picks] == ["Dark"]  # rated show dropped
    text = calls[0]["messages"][0]["content"]
    assert "TV shows for this request" in text
    assert "The Wire: 5/5" in text and "Heat: 4/5" in text and "hint to their taste" in text


def test_movie_prompt_unchanged_without_other_ratings():
    block = prompts.ratings_block({}, "movie")
    assert "movies ratings" in block and "(none yet)" in block and "taste" not in block


# ---- store ----
def test_tv_ratings_are_separate_from_movie_ratings():
    store.set_rating("Dune", 4)
    store.set_rating("Dune", 2, "tv")
    assert store.get_ratings() == {"Dune": 4}
    assert store.get_ratings("tv") == {"Dune": 2}
    assert store.remove_rating("Dune", "tv") and store.get_ratings() == {"Dune": 4}
    with pytest.raises(ValueError):
        store.get_ratings("book")


def test_watchlist_keeps_movie_and_show_with_same_title_apart():
    store.add_to_watchlist("Fargo", 1996)
    store.add_to_watchlist("Fargo", 2014, media="tv")
    store.add_to_watchlist("Fargo", media="tv")  # duplicate show: ignored
    assert store.get_watchlist() == [{"title": "Fargo", "year": 1996},
                                     {"title": "Fargo", "year": 2014, "media": "tv"}]
    assert [i["year"] for i in store.get_watchlist("tv")] == [2014]
    store.mark_watched("fargo", 5, "tv")
    assert store.get_ratings("tv") == {"Fargo": 5} and store.get_ratings() == {}
    assert store.get_watchlist() == [{"title": "Fargo", "year": 1996}]


# ---- pipeline ----
class FakeTmdb:
    def __init__(self, media):
        self.media = media

    def check(self):
        pass

    def find_movie(self, title, year=None, exact=True):
        return Movie(1 if self.media == "movie" else 2, title, year, self.media)

    def details(self, movie_id, country):
        return ["Netflix"], None


def test_watchlist_status_uses_tv_client_for_shows(monkeypatch):
    made = []

    def factory(media="movie"):
        made.append(media)
        return FakeTmdb(media)

    monkeypatch.setattr(pipeline, "TmdbClient", factory)
    items = [{"title": "Heat", "year": 1995}, {"title": "Fargo", "year": 2014, "media": "tv"}]
    pairs, notes = pipeline.watchlist_status(items, "NL")
    assert [(i["title"], r.movie.media) for i, r in pairs] == [("Heat", "movie"), ("Fargo", "tv")]
    assert sorted(made) == ["movie", "tv"] and notes == []


def test_lookup_tv_builds_tv_client(monkeypatch):
    monkeypatch.setattr(pipeline, "TmdbClient", lambda media="movie": FakeTmdb(media))
    result, _ = pipeline.lookup("Severance", "NL", media="tv")
    assert result.movie.url == "https://www.themoviedb.org/tv/2"


# ---- cli ----
def test_cli_tv_flag_for_rate_ratings_and_watchlist(capsys):
    assert cli.main(["rate", "--tv", "The Wire", "5"]) == 0
    assert cli.main(["ratings", "--tv"]) == 0
    assert "5/5  The Wire" in capsys.readouterr().out
    assert store.get_ratings() == {}
    assert cli.main(["watchlist", "add", "--tv", "Severance"]) == 0
    assert cli.main(["watchlist", "add", "Heat"]) == 0
    capsys.readouterr()
    assert cli.main(["watchlist", "list"]) == 0
    out = capsys.readouterr().out
    assert "- Severance [TV]" in out and "- Heat\n" in out
    assert cli.main(["watchlist", "list", "--tv"]) == 0
    assert "Heat" not in capsys.readouterr().out


def test_cli_suggest_tv_passes_media_and_both_ratings(monkeypatch, capsys):
    store.set_country("NL")
    store.add_service("Netflix")
    store.set_rating("Heat", 4)
    store.set_rating("The Wire", 5, "tv")
    store.add_to_watchlist("Dark", media="tv")
    store.add_to_watchlist("Alien")
    seen = {}

    def fake_run(kind, text, ratings, *args, **kw):
        seen.update(ratings=ratings, **kw)
        movie = Movie(66732, "Stranger Things", 2016, "tv")
        return [pipeline.Result(recommender.Pick(movie.title, 2016, "r"), movie,
                                ["Netflix"], Scores())], []

    monkeypatch.setattr(pipeline, "run", fake_run)
    assert cli.main(["suggest", "--tv", "eerie small town"]) == 0
    assert seen["media"] == "tv" and seen["ratings"] == {"The Wire": 5}
    assert seen["other_ratings"] == {"Heat": 4} and seen["exclude"] == ["Dark"]
    assert "TMDB: https://www.themoviedb.org/tv/66732" in capsys.readouterr().out


# ---- web ----
@pytest.fixture
def web():
    return create_app().test_client()


def post(client, path, body, method="post"):
    return getattr(client, method)(path, data=json.dumps(body), content_type="application/json")


def test_web_tv_rating_watchlist_and_state(web):
    assert post(web, "/api/rate", {"title": "The Bear", "rating": 4, "media": "tv"}).status_code == 200
    assert post(web, "/api/watchlist", {"title": "Shogun", "media": "tv"}).status_code == 200
    state = web.get("/api/state").get_json()
    assert state["tv_ratings"] == {"The Bear": 4} and state["ratings"] == {}
    assert state["watchlist"] == [{"title": "Shogun", "year": None, "media": "tv"}]
    assert post(web, "/api/watchlist/watched",
                {"title": "Shogun", "rating": 5, "media": "tv"}).status_code == 200
    assert store.get_ratings("tv") == {"The Bear": 4, "Shogun": 5}


def test_web_rejects_unknown_media(web):
    res = post(web, "/api/suggest", {"text": "x", "media": "podcast"})
    assert res.status_code == 400 and "media" in res.get_json()["error"]


def test_web_lookup_tv_result_has_tv_url(web, monkeypatch):
    def fake_lookup(title, country, media="movie", **_):
        movie = Movie(95396, "Severance", 2022, media)
        return pipeline.Result(recommender.Pick(movie.title, 2022, ""), movie, [], None), []

    monkeypatch.setattr(pipeline, "lookup", fake_lookup)
    body = post(web, "/api/lookup", {"title": "severance", "media": "tv"}).get_json()
    assert body["result"]["media"] == "tv"
    assert body["result"]["tmdb_url"] == "https://www.themoviedb.org/tv/95396"

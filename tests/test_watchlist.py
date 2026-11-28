import json

import pytest

from movie_pick import cli, pipeline, recommender, store
from movie_pick.omdb import Scores
from movie_pick.tmdb import Movie, TmdbError
from movie_pick.web import create_app


# ---- store ----
def test_add_is_idempotent_case_insensitive_and_remove():
    store.add_to_watchlist("Heat", 1995)
    store.add_to_watchlist(" heat ")
    assert store.get_watchlist() == [{"title": "Heat", "year": 1995}]
    assert store.remove_from_watchlist("HEAT") is True
    assert store.remove_from_watchlist("Heat") is False
    assert store.get_watchlist() == []


def test_add_rejects_empty_title():
    with pytest.raises(ValueError):
        store.add_to_watchlist("   ")


def test_mark_watched_moves_to_ratings_using_stored_title():
    store.add_to_watchlist("Heat", 1995)
    store.mark_watched("heat", 4)
    assert store.get_watchlist() == [] and store.get_ratings() == {"Heat": 4}


def test_mark_watched_bad_input_changes_nothing():
    store.add_to_watchlist("Heat")
    with pytest.raises(ValueError):
        store.mark_watched("Heat", 9)
    with pytest.raises(ValueError, match="not on your watchlist"):
        store.mark_watched("Nope", 3)
    assert [i["title"] for i in store.get_watchlist()] == ["Heat"] and store.get_ratings() == {}


def test_tmdb_id_stored_and_filled_in_later():
    store.add_to_watchlist("Heat", 1995)
    assert store.get_watchlist() == [{"title": "Heat", "year": 1995}]  # no key when unknown
    store.add_to_watchlist("Heat", 1995, 949)
    assert store.get_watchlist() == [{"title": "Heat", "year": 1995, "tmdb_id": 949}]
    store.add_to_watchlist("Heat", 1995, 1)  # an existing id is not overwritten
    assert store.get_watchlist()[0]["tmdb_id"] == 949


def test_cli_results_print_tmdb_link(capsys):
    r = pipeline.Result(recommender.Pick("Heat", 1995, ""), Movie(949, "Heat", 1995), ["Netflix"])
    cli._print_results([r], [])
    assert "TMDB: https://www.themoviedb.org/movie/949" in capsys.readouterr().out


# ---- pipeline ----
class FakeTmdb:
    def __init__(self, fail_for=None):
        self.fail_for = fail_for
        self.movies = {"Heat": Movie(1, "Heat", 1995), "Alien": Movie(2, "Alien", 1979),
                       "Se7en": Movie(3, "Se7en", 1995)}

    def check(self):
        pass

    def find_movie(self, title, year=None, exact=True):
        if title == self.fail_for:
            raise TmdbError("TMDB error (500).")
        m = self.movies.get(title)
        return m if m and (year is None or abs((m.year or 0) - year) <= 1) else None

    def details(self, movie_id, country):
        return (["Netflix"] if movie_id != 2 else []), f"tt{movie_id}"


def test_exclude_removes_watchlisted_title_from_suggestions(monkeypatch):
    monkeypatch.setattr(recommender, "suggest", lambda text, ratings, count, client=None, **_: [
        recommender.Pick("Heat", 1995, "a"), recommender.Pick("Se7en", 1995, "b")])
    results, notes = pipeline.run("suggest", "x", {}, ["Netflix"], "NL", count=5,
                                  tmdb_client=FakeTmdb(), exclude=["heat"])
    assert [r.movie.title for r in results] == ["Se7en"]
    assert any("1 title(s) already on your watchlist" in n for n in notes)


def test_exclude_applies_to_tmdb_similar():
    class Tmdb(FakeTmdb):
        def recommendations(self, movie_id):
            return [Movie(1, "Heat", 1995), Movie(3, "Se7en", 1995)]

    results, _ = pipeline.run_tmdb_similar("Alien", {}, ["Netflix"], "NL", tmdb_client=Tmdb(),
                                           exclude=["Se7en"])
    assert [r.movie.title for r in results] == ["Heat"]


def test_watchlist_status_found_missing_and_failed_items():
    items = [{"title": "Heat", "year": 1995}, {"title": "Ghost Movie", "year": None},
             {"title": "Alien", "year": 1900}, {"title": "Boom", "year": None}]
    tmdb = FakeTmdb(fail_for="Boom")
    pairs, notes = pipeline.watchlist_status(items, "NL", tmdb_client=tmdb)
    assert [(t["title"], r.movie.title, r.providers) for t, r in pairs] == [
        ("Heat", "Heat", ["Netflix"]), ("Alien", "Alien", [])]  # Alien found via year-less retry
    assert any("'Ghost Movie' was not found" in n for n in notes)
    assert any("'Boom'" in n and "500" in n for n in notes)


def test_watchlist_status_needs_country():
    with pytest.raises(pipeline.PipelineError, match="country"):
        pipeline.watchlist_status([], None, tmdb_client=FakeTmdb())


# ---- cli ----
def test_cli_add_list_watched_remove(capsys):
    assert cli.main(["watchlist", "add", "Heat", "--year", "1995"]) == 0
    assert cli.main(["watchlist", "list"]) == 0
    assert "- Heat (1995)" in capsys.readouterr().out
    assert cli.main(["watchlist", "watched", "Heat", "5"]) == 0
    assert store.get_ratings() == {"Heat": 5} and store.get_watchlist() == []
    assert cli.main(["watchlist", "remove", "Heat"]) == 0
    assert "Not on your watchlist" in capsys.readouterr().out


def test_cli_watchlist_errors(capsys):
    assert cli.main(["watchlist", "add"]) == 2
    assert cli.main(["watchlist", "watched", "Heat"]) == 2
    assert cli.main(["watchlist", "watched", "Heat", "3"]) == 2  # not on the list
    assert "not on your watchlist" in capsys.readouterr().err


def test_cli_list_check_uses_status(monkeypatch, capsys):
    store.set_country("NL")
    store.add_service("Netflix")
    store.add_to_watchlist("Heat")
    r = pipeline.Result(recommender.Pick("Heat", 1995, ""), Movie(1, "Heat", 1995),
                        ["Netflix"], Scores(8.3, None))
    monkeypatch.setattr(pipeline, "watchlist_status", lambda items, country: ([({"title": "Heat"}, r)], []))
    assert cli.main(["watchlist", "list", "--check"]) == 0
    out = capsys.readouterr().out
    assert "On your services: Netflix" in out and "IMDb 8.3" in out


def test_cli_suggest_passes_watchlist_as_exclude(monkeypatch):
    store.set_country("NL")
    store.add_service("Netflix")
    store.add_to_watchlist("Heat")
    seen = {}
    monkeypatch.setattr(pipeline, "run", lambda *a, **k: (seen.update(k), ([], []))[1])
    assert cli.main(["suggest", "x"]) == 0
    assert seen["exclude"] == ["Heat"]


# ---- web ----
@pytest.fixture
def client():
    return create_app().test_client()


def post(client, path, body, method="post"):
    return getattr(client, method)(path, data=json.dumps(body), content_type="application/json")


def test_web_watchlist_saves_tmdb_id(client):
    assert post(client, "/api/watchlist", {"title": "Heat", "year": 1995, "tmdb_id": 949}).status_code == 200
    assert client.get("/api/state").get_json()["watchlist"] == [
        {"title": "Heat", "year": 1995, "tmdb_id": 949}]
    assert post(client, "/api/watchlist", {"title": "X", "tmdb_id": "abc"}).status_code == 400


def test_web_watchlist_roundtrip(client):
    assert post(client, "/api/watchlist", {"title": "Heat", "year": 1995}).status_code == 200
    assert client.get("/api/state").get_json()["watchlist"] == [{"title": "Heat", "year": 1995}]
    assert post(client, "/api/watchlist/watched", {"title": "Heat", "rating": 5}).status_code == 200
    state = client.get("/api/state").get_json()
    assert state["watchlist"] == [] and state["ratings"] == {"Heat": 5}
    post(client, "/api/watchlist", {"title": "Alien"})
    assert post(client, "/api/watchlist", {"title": "Alien"}, method="delete").get_json() == {"removed": True}


@pytest.mark.parametrize("path,body", [
    ("/api/watchlist", {"title": " "}),
    ("/api/watchlist", {"title": "X", "year": "abc"}),
    ("/api/watchlist/watched", {"title": "X"}),
    ("/api/watchlist/watched", {"title": "X", "rating": 3}),
])
def test_web_watchlist_bad_input_is_400(client, path, body):
    assert post(client, path, body).status_code == 400


def test_web_check_availability(client, monkeypatch):
    store.add_to_watchlist("Heat")
    store.add_service("Netflix")
    r = pipeline.Result(recommender.Pick("Heat", 1995, ""), Movie(1, "Heat", 1995),
                        ["Netflix"], Scores(8.3, 94))
    monkeypatch.setattr(pipeline, "watchlist_status", lambda items, country: ([({"title": "Heat"}, r)], ["note"]))
    res = post(client, "/api/watchlist/check", {})
    body = res.get_json()
    assert res.status_code == 200 and body["notes"] == ["note"]
    assert body["results"][0]["watch_title"] == "Heat" and body["results"][0]["mine"] == ["Netflix"]


def test_web_watchlist_still_blocks_foreign_origin(client):
    res = client.post("/api/watchlist", data=json.dumps({"title": "Heat"}),
                      content_type="application/json", headers={"Origin": "http://evil.example"})
    assert res.status_code == 403 and store.get_watchlist() == []


def test_web_check_availability_caches_per_title(client, monkeypatch):
    store.set_country("NL")
    store.add_to_watchlist("Heat")
    calls = []

    def fake_status(items, country):
        calls.append([i["title"] for i in items])
        return [(i, pipeline.Result(recommender.Pick(i["title"], 1995, ""),
                                    Movie(len(calls), i["title"], 1995), ["Netflix"], None))
                for i in items], []
    monkeypatch.setattr(pipeline, "watchlist_status", fake_status)

    assert post(client, "/api/watchlist/check", {}).get_json()["results"][0]["mine"] == []
    store.add_service("Netflix")  # "mine" is recomputed from the cache
    body = post(client, "/api/watchlist/check", {}).get_json()
    assert calls == [["Heat"]] and body["results"][0]["mine"] == ["Netflix"]

    store.add_to_watchlist("Alien")  # only the new title is fetched
    body = post(client, "/api/watchlist/check", {}).get_json()
    assert calls[-1] == ["Alien"] and [r["watch_title"] for r in body["results"]] == ["Heat", "Alien"]

    post(client, "/api/watchlist/check", {"refresh": True})
    assert calls[-1] == ["Heat", "Alien"]


def test_watchlist_status_sorts_by_imdb_highest_first_unscored_last():
    class Omdb:
        SCORES = {"tt1": Scores(6.1), "tt2": None, "tt3": Scores(8.4), "tt4": Scores(7.0)}

        def get_scores(self, imdb_id):
            return self.SCORES[imdb_id] or Scores()

    class Tmdb(FakeTmdb):
        IDS = {"Low": 1, "None": 2, "High": 3, "Mid": 4}

        def find_movie(self, title, year=None, exact=True):
            return Movie(self.IDS[title], title, 2000)

        def details(self, movie_id, country):
            return [], f"tt{movie_id}"

    items = [{"title": t} for t in ("Low", "None", "High", "Mid")]
    pairs, _ = pipeline.watchlist_status(items, "NL", tmdb_client=Tmdb(), omdb_client=Omdb())
    assert [i["title"] for i, _ in pairs] == ["High", "Mid", "Low", "None"]

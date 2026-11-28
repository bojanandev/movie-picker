import json

import pytest

from movie_pick import pipeline, recommender, store
from movie_pick.omdb import Scores
from movie_pick.tmdb import Movie
from movie_pick.web import create_app


@pytest.fixture
def client():
    return create_app().test_client()


def post(client, path, body, method="post", **kw):
    return getattr(client, method)(path, data=json.dumps(body),
                                   content_type="application/json", **kw)


def test_index_served(client):
    res = client.get("/")
    assert res.status_code == 200 and b"Movie Pick" in res.data


def test_state_has_no_secret_values(client, monkeypatch):
    monkeypatch.setenv("TMDB_READ_TOKEN", "super-secret-token")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-secret")
    res = client.get("/api/state")
    assert b"super-secret-token" not in res.data and b"sk-ant-secret" not in res.data
    body = res.get_json()
    assert body["keys"] == {"anthropic": True, "gemini": False, "tmdb": True, "omdb": False}
    assert body["provider"] == "claude"


def test_rate_services_country_roundtrip(client):
    assert post(client, "/api/rate", {"title": "Inception", "rating": 5}).status_code == 200
    assert post(client, "/api/services", {"name": "Netflix"}).status_code == 200
    assert post(client, "/api/country", {"code": "nl"}).status_code == 200
    state = client.get("/api/state").get_json()
    assert state["ratings"] == {"Inception": 5}
    assert state["services"] == ["Netflix"] and state["country"] == "NL"

    assert post(client, "/api/rate", {"title": "Inception"}, method="delete").get_json() == {"removed": True}
    assert post(client, "/api/services", {"name": "netflix"}, method="delete").get_json() == {"removed": True}
    assert client.get("/api/state").get_json()["ratings"] == {}


@pytest.mark.parametrize("path,body", [
    ("/api/rate", {"title": "X", "rating": 9}),
    ("/api/rate", {"title": "  ", "rating": 3}),
    ("/api/rate", {"title": "X", "rating": "abc"}),
    ("/api/country", {"code": "Netherlands"}),
    ("/api/services", {}),
])
def test_bad_input_is_400_with_message(client, path, body):
    res = post(client, path, body)
    assert res.status_code == 400 and res.get_json()["error"]


def test_suggest_maps_results_and_passes_options(client, monkeypatch):
    seen = {}

    def fake_run(kind, text, ratings, services, country, any_service, count, **kw):
        seen.update(kind=kind, text=text, any_service=any_service, count=count, **kw)
        return ([pipeline.Result(recommender.Pick("Heat", 1995, "tense heist"),
                                 Movie(1, "Heat", 1995), ["Netflix"], Scores(8.3, 94))],
                ["a note"])

    monkeypatch.setattr(pipeline, "run", fake_run)
    store.add_service("netflix")
    res = post(client, "/api/suggest", {"kind": "similar_claude", "text": " Heat ", "count": "3",
                                        "any_service": True, "min_imdb": "7.5", "min_rt": ""})
    assert res.status_code == 200
    body = res.get_json()
    assert body["notes"] == ["a note"]
    assert body["results"] == [{"title": "Heat", "id": 1,
                                "media": "movie", "tmdb_url": "https://www.themoviedb.org/movie/1",
                                "year": 1995, "reason": "tense heist",
                                "providers": ["Netflix"], "mine": ["Netflix"],
                                "imdb": 8.3, "rt": 94, "sources": []}]
    assert seen == {"kind": "similar", "text": "Heat", "any_service": True, "count": 3,
                    "min_imdb": 7.5, "min_rt": None, "exclude": [],
                    "media": "movie", "other_ratings": {}, "ai": None}


def test_similar_default_uses_tmdb_not_claude(client, monkeypatch):
    def claude_must_not_run(*a, **k):
        raise AssertionError("Claude path was used")

    seen = {}

    def fake_tmdb_similar(title, ratings, services, country, any_service, count, **kw):
        seen.update(title=title, count=count, **kw)
        return [], ["none"]

    monkeypatch.setattr(pipeline, "run", claude_must_not_run)
    monkeypatch.setattr(pipeline, "run_tmdb_similar", fake_tmdb_similar)
    res = post(client, "/api/suggest", {"kind": "similar", "text": "Parasite"})
    assert res.status_code == 200 and res.get_json() == {"results": [], "notes": ["none"]}
    assert seen["title"] == "Parasite" and seen["count"] == 5


def test_lookup_endpoint(client, monkeypatch):
    store.add_service("Netflix")

    def fake_lookup(title, country, **_):
        return (pipeline.Result(recommender.Pick("Heat", 1995, ""), Movie(1, "Heat", 1995),
                                ["Netflix", "Hulu"], Scores(8.3, None)), [])

    monkeypatch.setattr(pipeline, "lookup", fake_lookup)
    res = post(client, "/api/lookup", {"title": "heat"})
    assert res.status_code == 200
    r = res.get_json()["result"]
    assert r["providers"] == ["Netflix", "Hulu"] and r["mine"] == ["Netflix"]
    assert r["imdb"] == 8.3 and r["rt"] is None
    assert post(client, "/api/lookup", {}).status_code == 400


def test_suggest_user_errors_are_400(client, monkeypatch):
    def boom(*a, **k):
        raise recommender.RecommenderError("Invalid API key.")

    monkeypatch.setattr(pipeline, "run", boom)
    res = post(client, "/api/suggest", {"kind": "suggest", "text": "x"})
    assert res.status_code == 400 and res.get_json() == {"error": "Invalid API key."}


@pytest.mark.parametrize("body", [
    {"text": "x", "count": 0}, {"text": "x", "count": 99}, {"text": "x", "kind": "nope"}, {"kind": "suggest"},
])
def test_suggest_validation(client, body):
    assert post(client, "/api/suggest", body).status_code == 400


def test_rejects_foreign_host_and_origin(client):
    assert client.get("/api/state", headers={"Host": "evil.example"}).status_code == 403
    res = post(client, "/api/services", {"name": "Netflix"}, headers={"Origin": "http://evil.example"})
    assert res.status_code == 403
    assert store.get_services() == []


def test_same_origin_post_allowed(client):
    res = post(client, "/api/services", {"name": "Netflix"}, headers={"Origin": "http://localhost"})
    assert res.status_code == 200


def test_non_json_post_rejected(client):
    res = client.post("/api/services", data="name=Netflix",
                      content_type="application/x-www-form-urlencoded")
    assert res.status_code == 415 and store.get_services() == []

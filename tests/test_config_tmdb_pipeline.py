import os

import httpx
import pytest

from movie_pick import cli, config, pipeline, recommender, store
from movie_pick.tmdb import Movie, TmdbClient, TmdbError


# ---- config ----
def test_parse_env_handles_comments_quotes_export():
    text = '# c\nA=1\nexport B="two words"\nC=\'x\'\n\nbad line\n'
    assert config.parse_env(text) == {"A": "1", "B": "two words", "C": "x"}


def test_load_env_does_not_override_and_returns_names_only(tmp_path, monkeypatch):
    f = tmp_path / ".env"
    f.write_text("TMDB_API_KEY=from-file\nOMDB_API_KEY=other\n", encoding="utf-8")
    monkeypatch.setenv("TMDB_API_KEY", "from-shell")
    loaded = config.load_env(f)
    assert loaded == ["OMDB_API_KEY"]
    assert os.environ["TMDB_API_KEY"] == "from-shell"
    monkeypatch.delenv("OMDB_API_KEY")


def test_parse_env_strips_inline_comments_but_not_quoted_hashes():
    parsed = config.parse_env('A=abc # alt\nB="x # y"\nC=a#b\n')
    assert parsed == {"A": "abc", "B": "x # y", "C": "a#b"}


def test_load_env_skips_empty_placeholders(tmp_path, monkeypatch):
    f = tmp_path / ".env"
    f.write_text("ANTHROPIC_API_KEY=\n", encoding="utf-8")
    assert config.load_env(f) == []
    assert "ANTHROPIC_API_KEY" not in os.environ


def test_load_env_missing_file_is_noop(tmp_path):
    assert config.load_env(tmp_path / "nope.env") == []


# ---- tmdb ----
def tmdb_client(handler, monkeypatch, token="t"):
    monkeypatch.setenv("TMDB_READ_TOKEN", token)
    http = httpx.Client(base_url="https://x", transport=httpx.MockTransport(handler))
    return TmdbClient(http)


def search_handler(results):
    def handler(request):
        return httpx.Response(200, json={"results": results})
    return handler


def test_tmdb_requires_credentials():
    with pytest.raises(TmdbError):
        TmdbClient()


def test_find_movie_matches_title_and_year(monkeypatch):
    c = tmdb_client(search_handler([
        {"id": 1, "title": "Heat", "original_title": "Heat", "release_date": "1995-12-15"},
    ]), monkeypatch)
    assert c.find_movie("Heat", 1995) == Movie(1, "Heat", 1995)


def test_find_movie_rejects_wrong_year_and_unrelated_title(monkeypatch):
    c = tmdb_client(search_handler([
        {"id": 1, "title": "Heat", "original_title": "Heat", "release_date": "2010-01-01"},
        {"id": 2, "title": "Totally Different", "original_title": "Totally Different",
         "release_date": "1995-01-01"},
    ]), monkeypatch)
    assert c.find_movie("Heat", 1995) is None


def test_find_movie_rejects_substring_title(monkeypatch):
    c = tmdb_client(search_handler([
        {"id": 1, "title": "Heat", "original_title": "Heat", "release_date": "1995-12-15"},
    ]), monkeypatch)
    assert c.find_movie("Heat Wave", 1996) is None


def test_find_movie_ignores_leading_the_and_needs_year_when_given(monkeypatch):
    c = tmdb_client(search_handler([
        {"id": 1, "title": "The Heat", "original_title": "The Heat", "release_date": ""},
    ]), monkeypatch)
    assert c.find_movie("Heat", None) == Movie(1, "The Heat", None)
    assert c.find_movie("Heat", 2013) is None  # year given but TMDB has none


def test_details_returns_flatrate_for_country_and_imdb_id(monkeypatch):
    seen = {}

    def handler(request):
        seen["params"] = dict(request.url.params)
        return httpx.Response(200, json={
            "external_ids": {"imdb_id": "tt0113277"},
            "watch/providers": {"results": {
                "NL": {"flatrate": [{"provider_name": "Netflix"}], "rent": [{"provider_name": "Apple TV"}]},
                "US": {"flatrate": [{"provider_name": "Hulu"}]},
            }},
        })
    c = tmdb_client(handler, monkeypatch)
    assert c.details(1, "nl") == (["Netflix"], "tt0113277")
    assert c.details(1, "FR") == ([], "tt0113277")
    assert seen["params"]["append_to_response"] == (
        "external_ids,watch/providers,credits,videos,release_dates")


def test_tmdb_non_json_reply_is_clean_error(monkeypatch):
    c = tmdb_client(lambda r: httpx.Response(200, text="<html>oops</html>"), monkeypatch)
    with pytest.raises(TmdbError, match="unreadable"):
        c.find_movie("Heat", 1995)


def test_tmdb_401_gives_clear_error(monkeypatch):
    c = tmdb_client(lambda r: httpx.Response(401), monkeypatch)
    with pytest.raises(TmdbError, match="rejected"):
        c.find_movie("Heat", 1995)


def test_token_sent_as_bearer(monkeypatch):
    seen = {}

    def handler(request):
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(200, json={"results": []})

    monkeypatch.setenv("TMDB_READ_TOKEN", "secret-token")
    http = httpx.Client(base_url="https://x", headers={"Authorization": "Bearer secret-token"},
                        transport=httpx.MockTransport(handler))
    TmdbClient(http).find_movie("X", 2000)
    assert seen["auth"] == "Bearer secret-token"


# ---- pipeline ----
class FakeTmdb:
    def __init__(self, movies, providers):
        self.movies, self.provs = movies, providers

    def check(self):
        pass

    def find_movie(self, title, year):
        return self.movies.get(title)

    def details(self, movie_id, country):
        return self.provs.get(movie_id, []), None


def fake_suggest(picks):
    def f(text, ratings, count, client=None, **_):
        return picks
    return f


PICKS = [
    recommender.Pick("Heat", 1995, "a"),
    recommender.Pick("Fake Film", 2020, "b"),
    recommender.Pick("Parasite", 2019, "c"),
    recommender.Pick("Alien", 1979, "d"),
]
TMDB = FakeTmdb(
    {"Heat": Movie(1, "Heat", 1995), "Parasite": Movie(2, "Parasite", 2019), "Alien": Movie(3, "Alien", 1979)},
    {1: ["Netflix"], 2: ["Amazon Prime Video"], 3: []},
)


def test_on_service_loose_matching():
    assert pipeline.on_service(["Amazon Prime Video"], ["Prime Video"])
    assert pipeline.on_service(["Disney Plus"], ["Disney+"])
    assert not pipeline.on_service(["Netflix"], ["Hulu"])
    assert not pipeline.on_service([], ["Netflix"])
    assert not pipeline.on_service(["Кинопоиск"], ["Netflix"])  # empty after normalizing


def test_pipeline_skips_duplicate_movie_ids(monkeypatch):
    monkeypatch.setattr(recommender, "suggest", fake_suggest(
        [recommender.Pick("Heat", 1995, "a"), recommender.Pick("Heat", 1995, "dup")]))
    results, _ = pipeline.run("suggest", "x", {}, ["Netflix"], "NL", count=5, tmdb_client=TMDB)
    assert len(results) == 1


def test_pipeline_checks_tmdb_before_calling_claude(monkeypatch):
    class BadTmdb:
        def check(self):
            raise TmdbError("TMDB rejected the credentials.")

    def must_not_run(*a, **k):
        raise AssertionError("Claude was called")

    monkeypatch.setattr(recommender, "suggest", must_not_run)
    with pytest.raises(TmdbError):
        pipeline.run("suggest", "x", {}, ["Netflix"], "NL", tmdb_client=BadTmdb())


def test_pipeline_filters_unverified_and_off_service(monkeypatch):
    monkeypatch.setattr(recommender, "suggest", fake_suggest(PICKS))
    results, notes = pipeline.run("suggest", "x", {}, ["Netflix"], "NL", count=5, tmdb_client=TMDB)
    assert [r.movie.title for r in results] == ["Heat"]
    text = " ".join(notes)
    assert "1 suggestion(s) not found" in text and "2 verified" in text and "Only 1 of 5" in text


def test_pipeline_any_service_keeps_verified_and_stops_at_count(monkeypatch):
    monkeypatch.setattr(recommender, "suggest", fake_suggest(PICKS))
    results, _ = pipeline.run("suggest", "x", {}, [], "NL", any_service=True, count=2, tmdb_client=TMDB)
    assert [r.movie.title for r in results] == ["Heat", "Parasite"]


def test_pipeline_needs_country_and_services():
    with pytest.raises(pipeline.PipelineError, match="country"):
        pipeline.run("suggest", "x", {}, ["Netflix"], None, tmdb_client=TMDB)
    with pytest.raises(pipeline.PipelineError, match="services"):
        pipeline.run("suggest", "x", {}, [], "NL", tmdb_client=TMDB)


# ---- cli ----
def test_cli_prints_results(monkeypatch, capsys):
    store.set_country("NL")
    store.add_service("Netflix")
    monkeypatch.setattr(recommender, "suggest", fake_suggest(PICKS))
    monkeypatch.setattr(pipeline, "TmdbClient", lambda **_: TMDB)
    assert cli.main(["suggest", "heist", "--count", "1"]) == 0
    out = capsys.readouterr().out
    assert "1. Heat (1995)" in out and "Streaming: Netflix" in out


def test_cli_missing_tmdb_creds_is_clean_error(monkeypatch, capsys):
    store.set_country("NL")
    store.add_service("Netflix")
    assert cli.main(["suggest", "x"]) == 2
    assert "TMDB" in capsys.readouterr().err

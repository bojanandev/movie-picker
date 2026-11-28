import httpx
import pytest

from movie_pick import cli, pipeline, recommender, store
from movie_pick.omdb import Scores
from movie_pick.tmdb import Movie, TmdbClient


# ---- tmdb ----
def tmdb_client(handler, monkeypatch):
    monkeypatch.setenv("TMDB_READ_TOKEN", "t")
    return TmdbClient(httpx.Client(base_url="https://x", transport=httpx.MockTransport(handler)))


def test_find_movie_not_exact_takes_top_hit(monkeypatch):
    results = [{"id": 7, "title": "Heat", "original_title": "Heat", "release_date": "1995-12-15"}]
    c = tmdb_client(lambda r: httpx.Response(200, json={"results": results}), monkeypatch)
    assert c.find_movie("heat", exact=False) == Movie(7, "Heat", 1995)
    assert c.find_movie("hea", exact=True) is None


def test_recommendations_parsed(monkeypatch):
    items = [{"id": 1, "title": "A", "release_date": "2001-01-01"},
             {"id": 2, "title": "B", "release_date": ""}, {"id": 3}]
    c = tmdb_client(lambda r: httpx.Response(200, json={"results": items}), monkeypatch)
    assert c.recommendations(9) == [Movie(1, "A", 2001), Movie(2, "B", None)]


# ---- pipeline ----
class FakeTmdb:
    def __init__(self):
        self.source = Movie(10, "Parasite", 2019)
        self.recs = [Movie(10, "Parasite", 2019), Movie(1, "Burning", 2018),
                     Movie(2, "Memories of Murder", 2003), Movie(3, "Oldboy", 2003)]
        self.provs = {1: ["Netflix"], 2: ["Hulu"], 3: ["Netflix"], 10: ["Netflix", "Hulu"]}

    def check(self):
        pass

    def find_movie(self, title, year=None, exact=True):
        return self.source if title.lower() == "parasite" else None

    def recommendations(self, movie_id):
        assert movie_id == 10
        return self.recs

    def details(self, movie_id, country):
        return self.provs.get(movie_id, []), f"tt{movie_id}"


class FakeOmdb:
    def get_scores(self, imdb_id):
        return {"tt1": Scores(7.5, 90), "tt3": Scores(8.4, 80)}.get(imdb_id, Scores())


def test_tmdb_similar_excludes_source_and_rated_and_filters_services():
    results, notes = pipeline.run_tmdb_similar(
        "Parasite", {"Oldboy": 4}, ["Netflix"], "NL", count=5, tmdb_client=FakeTmdb())
    assert [r.movie.title for r in results] == ["Burning"]
    assert "TMDB recommends it for fans of Parasite" in results[0].pick.reason
    assert any("not on your services" in n for n in notes)


def test_tmdb_similar_thresholds_and_ranking():
    results, _ = pipeline.run_tmdb_similar(
        "Parasite", {}, ["Netflix"], "NL", count=5, min_imdb=8.0,
        tmdb_client=FakeTmdb(), omdb_client=FakeOmdb())
    assert [r.movie.title for r in results] == ["Oldboy"]


def test_tmdb_similar_unknown_title_is_clear_error():
    with pytest.raises(pipeline.PipelineError, match="Could not find 'Nope'"):
        pipeline.run_tmdb_similar("Nope", {}, ["Netflix"], "NL", tmdb_client=FakeTmdb())


def test_tmdb_similar_needs_country():
    with pytest.raises(pipeline.PipelineError, match="country"):
        pipeline.run_tmdb_similar("Parasite", {}, ["Netflix"], None, tmdb_client=FakeTmdb())


def test_lookup_returns_all_providers_and_scores():
    result, notes = pipeline.lookup("Parasite", "NL", tmdb_client=FakeTmdb(), omdb_client=FakeOmdb())
    assert result.providers == ["Netflix", "Hulu"] and notes == []
    assert result.scores == Scores()  # fake has no entry for tt10
    with pytest.raises(pipeline.PipelineError):
        pipeline.lookup("Nope", "NL", tmdb_client=FakeTmdb())


# ---- cli ----
def test_cli_similar_defaults_to_tmdb_and_claude_flag_switches(monkeypatch, capsys):
    store.set_country("NL")
    store.add_service("Netflix")
    calls = []
    monkeypatch.setattr(pipeline, "run_tmdb_similar",
                        lambda *a, **k: (calls.append("tmdb"), ([], []))[1])
    monkeypatch.setattr(pipeline, "run",
                        lambda *a, **k: (calls.append(("claude", a[0])), ([], []))[1])
    assert cli.main(["similar", "Parasite"]) == 0
    assert cli.main(["similar", "Parasite", "--claude"]) == 0
    assert calls == ["tmdb", ("claude", "similar")]


def test_cli_lookup_prints_services_match(monkeypatch, capsys):
    store.set_country("NL")
    store.add_service("Netflix")
    result = pipeline.Result(recommender.Pick("Heat", 1995, ""), Movie(1, "Heat", 1995),
                             ["Netflix", "Hulu"], Scores(8.3, 94))
    monkeypatch.setattr(pipeline, "lookup", lambda title, country, **_: (result, []))
    assert cli.main(["lookup", "heat"]) == 0
    out = capsys.readouterr().out
    assert "Heat (1995)" in out and "Streaming: Netflix, Hulu" in out
    assert "On your services: Netflix" in out and "IMDb 8.3" in out

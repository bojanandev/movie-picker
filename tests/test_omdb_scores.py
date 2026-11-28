import httpx
import pytest

from movie_pick import cli, pipeline, recommender, store
from movie_pick.omdb import OmdbClient, OmdbError, Scores, parse_scores
from movie_pick.tmdb import Movie


# ---- omdb ----
def test_parse_scores_full_and_na():
    full = {"imdbRating": "8.3", "Ratings": [{"Source": "Rotten Tomatoes", "Value": "94%"}]}
    assert parse_scores(full) == Scores(8.3, 94)
    assert parse_scores({"imdbRating": "N/A", "Ratings": []}) == Scores(None, None)


def omdb_client(payload, monkeypatch, status=200):
    monkeypatch.setenv("OMDB_API_KEY", "k")
    http = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(status, json=payload)))
    return OmdbClient(http)


def test_omdb_requires_key():
    with pytest.raises(OmdbError, match="OMDB_API_KEY"):
        OmdbClient()


def test_omdb_limit_and_bad_key_messages(monkeypatch):
    c = omdb_client({"Response": "False", "Error": "Request limit reached!"}, monkeypatch)
    with pytest.raises(OmdbError, match="limit"):
        c.get_scores("tt1")
    c = omdb_client({"Response": "False", "Error": "Invalid API key!"}, monkeypatch)
    with pytest.raises(OmdbError, match="rejected"):
        c.get_scores("tt1")


def test_omdb_401_body_distinguishes_limit_from_bad_key(monkeypatch):
    c = omdb_client({"Response": "False", "Error": "Request limit reached!"}, monkeypatch, status=401)
    with pytest.raises(OmdbError, match="daily request limit"):
        c.get_scores("tt1")
    c = omdb_client({"Response": "False", "Error": "Invalid API key!"}, monkeypatch, status=401)
    with pytest.raises(OmdbError, match="Check OMDB_API_KEY"):
        c.get_scores("tt1")


def test_omdb_non_json_reply_is_clean_error(monkeypatch):
    monkeypatch.setenv("OMDB_API_KEY", "k")
    http = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, text="<html>")))
    with pytest.raises(OmdbError, match="unreadable"):
        OmdbClient(http).get_scores("tt1")


def test_omdb_not_found_is_empty_scores(monkeypatch):
    c = omdb_client({"Response": "False", "Error": "Incorrect IMDb ID."}, monkeypatch)
    assert c.get_scores("tt1") == Scores()


# ---- pipeline ----
class FakeTmdb:
    def check(self):
        pass

    def find_movie(self, title, year):
        return {"A": Movie(1, "A", 2000), "B": Movie(2, "B", 2001), "C": Movie(3, "C", 2002)}[title]

    def details(self, movie_id, country):
        return ["Netflix"], f"tt{movie_id}"


class FakeOmdb:
    def __init__(self, table, fail=False):
        self.table, self.fail = table, fail

    def get_scores(self, imdb_id):
        if self.fail:
            raise OmdbError("OMDb daily request limit reached (free tier: 1000/day).")
        return self.table[imdb_id]


def picks(monkeypatch):
    monkeypatch.setattr(
        recommender, "suggest",
        lambda text, ratings, count, client=None, **_: [
            recommender.Pick("A", 2000, "a"), recommender.Pick("B", 2001, "b"),
            recommender.Pick("C", 2002, "c"),
        ],
    )


TABLE = {"tt1": Scores(6.0, 50), "tt2": Scores(9.0, 98), "tt3": Scores(None, None)}


def run(monkeypatch, **kw):
    picks(monkeypatch)
    return pipeline.run("suggest", "x", {}, ["Netflix"], "NL", tmdb_client=FakeTmdb(), **kw)


def test_thresholds_exclude_low_and_unscored(monkeypatch):
    results, notes = run(monkeypatch, min_imdb=7.0, omdb_client=FakeOmdb(TABLE))
    assert [r.movie.title for r in results] == ["B"]
    assert any("below your score threshold" in n for n in notes)


def test_ranking_blends_fit_and_scores(monkeypatch):
    results, _ = run(monkeypatch, omdb_client=FakeOmdb(TABLE))
    # B has top scores, so it outranks A despite Claude listing A first
    assert [r.movie.title for r in results][0] == "B"
    assert len(results) == 3


def test_thresholds_without_key_is_setup_error(monkeypatch):
    picks(monkeypatch)
    with pytest.raises(pipeline.PipelineError, match="OMDB_API_KEY"):
        pipeline.run("suggest", "x", {}, ["Netflix"], "NL", min_rt=80, tmdb_client=FakeTmdb())


def test_omdb_failure_degrades_without_thresholds(monkeypatch):
    results, notes = run(monkeypatch, omdb_client=FakeOmdb(TABLE, fail=True))
    assert len(results) == 3 and all(r.scores is None for r in results)
    assert any("Scores unavailable" in n for n in notes)


def test_omdb_failure_is_fatal_with_thresholds(monkeypatch):
    with pytest.raises(OmdbError):
        run(monkeypatch, min_imdb=7, omdb_client=FakeOmdb(TABLE, fail=True))


# ---- cli ----
def test_cli_shows_scores(monkeypatch, capsys):
    store.set_country("NL")
    store.add_service("Netflix")
    picks(monkeypatch)
    monkeypatch.setattr(pipeline, "TmdbClient", lambda **_: FakeTmdb())
    monkeypatch.setattr(pipeline, "OmdbClient", lambda: FakeOmdb(TABLE))
    assert cli.main(["suggest", "x", "--count", "1", "--min-imdb", "7"]) == 0
    assert "Scores: IMDb 9.0 | RT 98%" in capsys.readouterr().out

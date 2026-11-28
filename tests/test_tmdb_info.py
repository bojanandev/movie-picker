"""TMDB display details: poster, director/creators, cast, genres, age rating, trailer."""
import httpx

from movie_pick import cli, pipeline, recommender, store
from movie_pick.tmdb import Info, Movie, TmdbClient, parse_info
from movie_pick.web import create_app

MOVIE_DATA = {
    "poster_path": "/abc123.jpg",
    "backdrop_path": "/../evil.jpg",
    "overview": "A heist.",
    "genres": [{"name": "Crime"}, {"name": "Thriller"}],
    "runtime": 170,
    "credits": {
        "crew": [{"job": "Director", "name": "Michael Mann"}, {"job": "Writer", "name": "X"}],
        "cast": [{"name": f"Actor {i}", "order": i} for i in range(7, -1, -1)],
    },
    "videos": {"results": [
        {"site": "Vimeo", "type": "Trailer", "key": "zzzzzz"},
        {"site": "YouTube", "type": "Teaser", "key": "teaser1"},
        {"site": "YouTube", "type": "Trailer", "key": "trail_1", "official": True},
    ]},
    "release_dates": {"results": [
        {"iso_3166_1": "US", "release_dates": [{"certification": "R", "type": 3}]},
        {"iso_3166_1": "NL", "release_dates": [{"certification": "", "type": 4},
                                                {"certification": "16", "type": 3}]},
    ]},
}


def test_parse_info_movie():
    info = parse_info(MOVIE_DATA, "movie", "nl")
    assert info.poster == "https://image.tmdb.org/t/p/w342/abc123.jpg"
    assert info.backdrop is None  # unsafe path rejected
    assert info.directors == ["Michael Mann"]
    assert info.cast == ["Actor 0", "Actor 1", "Actor 2", "Actor 3", "Actor 4"]
    assert info.genres == ["Crime", "Thriller"] and info.runtime == 170
    assert (info.certification, info.certification_country) == ("16", "NL")
    assert info.trailer == "https://www.youtube.com/watch?v=trail_1"


def test_certification_falls_back_to_us_then_none():
    assert parse_info(MOVIE_DATA, "movie", "FR").certification == "R"
    assert parse_info({}, "movie", "NL").certification is None
    assert parse_info({}, "movie", "NL") == Info()


def test_parse_info_tv_uses_creators_and_content_ratings():
    data = {"created_by": [{"name": "Dan Erickson"}], "number_of_seasons": 2,
            "episode_run_time": [55],
            "content_ratings": {"results": [{"iso_3166_1": "US", "rating": "TV-MA"}]}}
    info = parse_info(data, "tv", "NL")
    assert info.directors == ["Dan Erickson"] and info.seasons == 2 and info.runtime == 55
    assert (info.certification, info.certification_country) == ("TV-MA", "US")


def test_details_full_tv_asks_for_content_ratings(monkeypatch):
    seen = {}

    def handler(request):
        seen["params"] = dict(request.url.params)
        return httpx.Response(200, json={"poster_path": "/p.png"})
    monkeypatch.setenv("TMDB_READ_TOKEN", "t")
    http = httpx.Client(base_url="https://x", transport=httpx.MockTransport(handler))
    providers, imdb_id, info = TmdbClient(http, media="tv").details_full(5, "NL")
    assert seen["params"]["append_to_response"].endswith("credits,videos,content_ratings")
    assert info.poster.endswith("/w342/p.png") and providers == [] and imdb_id is None


class InfoTmdb:
    def check(self):
        pass

    def find_movie(self, title, year=None, exact=True):
        return Movie(1, "Heat", 1995)

    def details_full(self, movie_id, country):
        return ["Netflix"], None, parse_info(MOVIE_DATA, "movie", country)


def test_lookup_carries_info_to_cli_and_web(monkeypatch, capsys):
    store.set_country("NL")
    store.add_service("Netflix")
    real = pipeline.lookup
    monkeypatch.setattr(pipeline, "lookup",
                        lambda *a, **k: real(*a, **{**k, "tmdb_client": InfoTmdb()}))
    assert cli.main(["lookup", "Heat"]) == 0
    out = capsys.readouterr().out
    assert "Heat (1995) [16]" in out and "Director: Michael Mann" in out
    assert "Crime, Thriller | 170 min" in out and "Cast: Actor 0" in out

    client = create_app().test_client()
    data = client.post("/api/lookup", json={"title": "Heat"},
                       headers={"Host": "127.0.0.1"}).get_json()["result"]
    assert data["poster"].endswith("/abc123.jpg") and data["certification"] == "16"
    assert data["directors"] == ["Michael Mann"] and data["trailer"].endswith("trail_1")

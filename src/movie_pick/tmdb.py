"""TMDB client: verify that a movie exists and see where it streams."""
import os
import re
from dataclasses import dataclass

import httpx

BASE_URL = "https://api.themoviedb.org/3"


class TmdbError(Exception):
    """A user-facing TMDB failure (missing credentials, bad token, network)."""


@dataclass
class Movie:
    id: int
    title: str
    year: int | None


def normalize(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _year(release_date: str | None) -> int | None:
    head = (release_date or "")[:4]
    return int(head) if head.isdigit() else None


def _same_title(a: str, b: str) -> bool:
    """Equal after normalization, ignoring a leading 'The'."""
    a, b = normalize(a), normalize(b)
    a, b = a.removeprefix("the"), b.removeprefix("the")
    return bool(a) and a == b


class TmdbClient:
    def __init__(self, http: httpx.Client | None = None):
        token = os.environ.get("TMDB_READ_TOKEN")
        key = os.environ.get("TMDB_API_KEY")
        if not token and not key:
            raise TmdbError("No TMDB credentials. Set TMDB_READ_TOKEN (or TMDB_API_KEY).")
        self._params = {} if token else {"api_key": key}
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        self._http = http or httpx.Client(base_url=BASE_URL, headers=headers, timeout=10.0)

    def _get(self, path: str, **params) -> dict:
        try:
            resp = self._http.get(path, params={**self._params, **params})
        except httpx.HTTPError as e:
            raise TmdbError("Could not reach TMDB. Check your network.") from e
        if resp.status_code == 401:
            raise TmdbError("TMDB rejected the credentials. Check TMDB_READ_TOKEN / TMDB_API_KEY.")
        if resp.status_code == 429:
            raise TmdbError("TMDB rate limit hit. Try again shortly.")
        if resp.status_code >= 400:
            raise TmdbError(f"TMDB error ({resp.status_code}).")
        try:
            return resp.json()
        except ValueError as e:
            raise TmdbError("TMDB returned an unreadable reply.") from e

    def check(self) -> None:
        """Cheap authenticated request, so bad credentials fail before paid calls."""
        self._get("/configuration")

    def find_movie(self, title: str, year: int | None = None, exact: bool = True) -> Movie | None:
        """Return the matching movie, or None if TMDB has no close match.

        exact=True (verifying Claude's output) requires the same title (ignoring
        case, punctuation and a leading 'The') and, when a year is given, a release
        year within 1 of it, so a hallucinated title doesn't get "verified" by a
        different film. exact=False (a title the user typed) takes TMDB's top hit.
        """
        for item in self._get("/search/movie", query=title).get("results", []):
            if exact and not any(
                _same_title(title, item.get(k, "")) for k in ("title", "original_title")
            ):
                continue
            found_year = _year(item.get("release_date"))
            if year is not None and (found_year is None or abs(found_year - year) > 1):
                continue
            return Movie(item["id"], item.get("title", title), found_year)
        return None

    def recommendations(self, movie_id: int) -> list[Movie]:
        """TMDB's own recommendations for a movie, best first."""
        items = self._get(f"/movie/{movie_id}/recommendations").get("results", [])
        return [Movie(i["id"], i["title"], _year(i.get("release_date"))) for i in items if i.get("title")]

    def details(self, movie_id: int, country: str) -> tuple[list[str], str | None]:
        """One call: (subscription streaming services in a country, IMDb id)."""
        data = self._get(
            f"/movie/{movie_id}", append_to_response="external_ids,watch/providers"
        )
        imdb_id = (data.get("external_ids") or {}).get("imdb_id") or None
        region = (data.get("watch/providers") or {}).get("results", {}).get(country.upper(), {})
        return [p["provider_name"] for p in region.get("flatrate", [])], imdb_id

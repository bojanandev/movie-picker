"""OMDb client: IMDb rating and Rotten Tomatoes score for a movie."""
import os
from dataclasses import dataclass

import httpx

BASE_URL = "https://www.omdbapi.com/"


class OmdbError(Exception):
    """A user-facing OMDb failure (missing key, bad key, daily limit, network)."""


@dataclass
class Scores:
    imdb: float | None = None  # 0-10
    rt: int | None = None  # 0-100


def parse_scores(data: dict) -> Scores:
    imdb = None
    try:
        imdb = float(data.get("imdbRating", ""))
    except ValueError:
        pass
    rt = None
    for rating in data.get("Ratings", []):
        if rating.get("Source") == "Rotten Tomatoes":
            value = rating.get("Value", "").rstrip("%")
            rt = int(value) if value.isdigit() else None
    return Scores(imdb, rt)


class OmdbClient:
    def __init__(self, http: httpx.Client | None = None):
        key = os.environ.get("OMDB_API_KEY")
        if not key:
            raise OmdbError("No OMDb key. Set OMDB_API_KEY (free at omdbapi.com).")
        self._key = key
        self._http = http or httpx.Client(timeout=10.0)

    def get_scores(self, imdb_id: str) -> Scores:
        try:
            resp = self._http.get(BASE_URL, params={"apikey": self._key, "i": imdb_id})
        except httpx.HTTPError:
            raise OmdbError("Could not reach OMDb. Check your network.") from None
        try:
            data = resp.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            if resp.status_code >= 400:
                raise OmdbError(f"OMDb error ({resp.status_code}).")
            raise OmdbError("OMDb returned an unreadable reply.")
        # OMDb reports a bad key and the daily limit as HTTP 401 with a JSON body.
        if data.get("Response") == "False" or resp.status_code >= 400:
            error = str(data.get("Error", "")).lower()
            if "limit" in error:
                raise OmdbError("OMDb daily request limit reached (free tier: 1000/day).")
            if "key" in error:
                raise OmdbError("OMDb rejected the key. Check OMDB_API_KEY.")
            if resp.status_code >= 400:
                raise OmdbError(f"OMDb error ({resp.status_code}).")
            return Scores()  # e.g. movie not found: no scores, not a failure
        return parse_scores(data)

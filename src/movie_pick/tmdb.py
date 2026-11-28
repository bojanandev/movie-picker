"""TMDB client: verify that a movie or TV show exists and see where it streams."""
import os
import re
from dataclasses import dataclass, field

import httpx

BASE_URL = "https://api.themoviedb.org/3"
SITE_URL = "https://www.themoviedb.org"
IMAGE_URL = "https://image.tmdb.org/t/p"
YOUTUBE_URL = "https://www.youtube.com/watch?v="
MEDIA = ("movie", "tv")

# TMDB names the same fields differently for movies and TV shows.
_FIELDS = {
    "movie": ("title", "original_title", "release_date"),
    "tv": ("name", "original_name", "first_air_date"),
}


def check_media(media: str) -> str:
    if media not in MEDIA:
        raise ValueError(f"media must be 'movie' or 'tv' (got '{media}')")
    return media


class TmdbError(Exception):
    """A user-facing TMDB failure (missing credentials, bad token, network)."""


@dataclass
class Movie:
    """A TMDB title. Despite the name it can be a TV show (media='tv'); year = first air year."""
    id: int
    title: str
    year: int | None
    media: str = "movie"

    @property
    def url(self) -> str:
        return f"{SITE_URL}/{self.media}/{int(self.id)}"


@dataclass
class Info:
    """Extra TMDB facts for display only (never used for filtering)."""
    poster: str | None = None        # full image URL (w342)
    backdrop: str | None = None      # full image URL (w780)
    overview: str = ""
    genres: list[str] = field(default_factory=list)
    runtime: int | None = None       # minutes (movies)
    seasons: int | None = None       # number of seasons (TV)
    directors: list[str] = field(default_factory=list)  # movies: directors; TV: creators
    cast: list[str] = field(default_factory=list)       # top billed, at most 5
    certification: str | None = None  # age rating, e.g. "12" or "PG-13"
    certification_country: str | None = None
    trailer: str | None = None       # YouTube URL


def _image(path, size: str) -> str | None:
    if isinstance(path, str) and re.fullmatch(r"/[A-Za-z0-9_\-]+\.(jpg|jpeg|png|webp)", path):
        return f"{IMAGE_URL}/{size}{path}"
    return None


def _certifications(data: dict, media: str) -> dict[str, str]:
    """Country code -> age rating, from release_dates (movies) or content_ratings (TV)."""
    out = {}
    if media == "tv":
        for row in (data.get("content_ratings") or {}).get("results", []):
            if row.get("rating"):
                out.setdefault(row.get("iso_3166_1", ""), row["rating"])
        return out
    for row in (data.get("release_dates") or {}).get("results", []):
        dates = row.get("release_dates", [])
        # Prefer the theatrical release (type 3), then any non-empty one.
        ordered = sorted(dates, key=lambda d: d.get("type") != 3)
        for d in ordered:
            if d.get("certification"):
                out.setdefault(row.get("iso_3166_1", ""), d["certification"].strip())
                break
    return out


def _trailer(data: dict) -> str | None:
    videos = (data.get("videos") or {}).get("results", [])
    picks = [v for v in videos if v.get("site") == "YouTube"
             and re.fullmatch(r"[A-Za-z0-9_\-]{6,20}", v.get("key") or "")]
    picks.sort(key=lambda v: (v.get("type") != "Trailer", not v.get("official", False)))
    return YOUTUBE_URL + picks[0]["key"] if picks else None


def parse_info(data: dict, media: str, country: str) -> Info:
    credits = data.get("credits") or {}
    if media == "tv":
        directors = [c["name"] for c in data.get("created_by", []) if c.get("name")]
    else:
        directors = [c["name"] for c in credits.get("crew", [])
                     if c.get("job") == "Director" and c.get("name")]
    cast = [c["name"] for c in sorted(credits.get("cast", []), key=lambda c: c.get("order", 99))
            if c.get("name")][:5]
    runtime = data.get("runtime") if media == "movie" else None
    if media == "tv" and not runtime and data.get("episode_run_time"):
        runtime = data["episode_run_time"][0]
    certs = _certifications(data, media)
    country = country.upper()
    cert_country = country if country in certs else ("US" if "US" in certs else None)
    return Info(
        poster=_image(data.get("poster_path"), "w342"),
        backdrop=_image(data.get("backdrop_path"), "w780"),
        overview=data.get("overview") or "",
        genres=[g["name"] for g in data.get("genres", []) if g.get("name")],
        runtime=runtime if isinstance(runtime, int) and runtime > 0 else None,
        seasons=data.get("number_of_seasons") if media == "tv" else None,
        directors=list(dict.fromkeys(directors))[:3],
        cast=cast,
        certification=certs.get(cert_country) if cert_country else None,
        certification_country=cert_country,
        trailer=_trailer(data),
    )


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
    """Talks to TMDB about one media type: movies (default) or TV shows (media='tv')."""

    def __init__(self, http: httpx.Client | None = None, media: str = "movie"):
        self.media = check_media(media)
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

    def _movie(self, item: dict, fallback_title: str = "") -> Movie:
        name, _, date = _FIELDS[self.media]
        return Movie(item["id"], item.get(name) or fallback_title, _year(item.get(date)), self.media)

    def find_movie(self, title: str, year: int | None = None, exact: bool = True) -> Movie | None:
        """Return the matching movie (or show), or None if TMDB has no close match.

        exact=True (verifying Claude's output) requires the same title (ignoring
        case, punctuation and a leading 'The') and, when a year is given, a release
        year within 1 of it, so a hallucinated title doesn't get "verified" by a
        different film. exact=False (a title the user typed) takes TMDB's top hit.
        """
        name, original, _ = _FIELDS[self.media]
        for item in self._get(f"/search/{self.media}", query=title).get("results", []):
            if exact and not any(_same_title(title, item.get(k, "")) for k in (name, original)):
                continue
            movie = self._movie(item, title)
            if year is not None and (movie.year is None or abs(movie.year - year) > 1):
                continue
            return movie
        return None

    def recommendations(self, movie_id: int) -> list[Movie]:
        """TMDB's own recommendations for a movie (or show), best first."""
        name = _FIELDS[self.media][0]
        items = self._get(f"/{self.media}/{movie_id}/recommendations").get("results", [])
        return [self._movie(i) for i in items if i.get(name)]

    def well_known(self, page: int = 1) -> list[tuple[Movie, Info]]:
        """Titles most people have seen (TMDB discover, most votes first), with poster and
        plot from the same list call. 20 per page; used by the quick rate screen."""
        name = _FIELDS[self.media][0]
        data = self._get(f"/discover/{self.media}", sort_by="vote_count.desc", page=page,
                         include_adult="false")
        out = []
        for item in data.get("results", []):
            if not item.get(name) or not isinstance(item.get("id"), int):
                continue
            info = Info(poster=_image(item.get("poster_path"), "w342"),
                        overview=item.get("overview") or "")
            out.append((self._movie(item), info))
        return out

    def details(self, movie_id: int, country: str) -> tuple[list[str], str | None]:
        """One call: (subscription streaming services in a country, IMDb id)."""
        providers, imdb_id, _ = self.details_full(movie_id, country)
        return providers, imdb_id

    def details_full(self, movie_id: int, country: str) -> tuple[list[str], str | None, Info]:
        """One call: streaming services in a country, IMDb id, and display Info
        (poster, director/creators, cast, genres, runtime, age rating, trailer)."""
        ratings = "content_ratings" if self.media == "tv" else "release_dates"
        data = self._get(
            f"/{self.media}/{movie_id}",
            append_to_response=f"external_ids,watch/providers,credits,videos,{ratings}",
        )
        imdb_id = (data.get("external_ids") or {}).get("imdb_id") or None
        region = (data.get("watch/providers") or {}).get("results", {}).get(country.upper(), {})
        providers = [p["provider_name"] for p in region.get("flatrate", [])]
        return providers, imdb_id, parse_info(data, self.media, country)

"""Ask an AI model (Claude or Gemini) for movie recommendations and parse the JSON reply."""
import json
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

import anthropic

from . import prompts
from .tmdb import normalize

DEFAULT_MODEL = "claude-sonnet-5-5"
# Alias for Google's newest Flash model. Override with MOVIE_PICK_GEMINI_MODEL if it is
# missing or has no free quota on your account.
DEFAULT_GEMINI_MODEL = "gemini-flash-latest"
PROVIDERS = ("claude", "gemini", "both")
LABELS = {"claude": "Claude", "gemini": "Gemini"}
# Server-side refusal fallback: if the requested model declines for policy reasons, the API
# re-runs the same request on a fallback model inside the same call. "default" lets the server
# pick the fallback per refusal category; on a model without fallbacks it is a no-op.
FALLBACK_BETA = "server-side-fallback-2026-07-01"

PICKS_SCHEMA = {
    "type": "object",
    "properties": {
        "picks": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "year": {"type": "integer"},
                    "reason": {"type": "string"},
                },
                "required": ["title", "year", "reason"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["picks"],
    "additionalProperties": False,
}

GEMINI_FORMAT_NOTE = (
    '\nReply with JSON only, in exactly this shape: '
    '{"picks": [{"title": "...", "year": 1999, "reason": "..."}]}'
)


class RecommenderError(Exception):
    """A user-facing failure (bad credentials, rate limit, refusal, bad reply)."""


@dataclass
class Pick:
    title: str
    year: int
    reason: str
    sources: list[str] = field(default_factory=list)  # which models suggested it


def provider(name: str | None = None) -> str:
    """The provider to use: `name` if given (a per-search choice), else MOVIE_PICK_PROVIDER."""
    if name is None:
        name = os.environ.get("MOVIE_PICK_PROVIDER", "claude")
    name = name.strip().lower() or "claude"
    if name not in PROVIDERS:
        raise RecommenderError(
            f"MOVIE_PICK_PROVIDER must be one of: {', '.join(PROVIDERS)} (got '{name}')."
        )
    return name


def parse_picks(text: str, rated: set[str] | None = None) -> list[Pick]:
    """Parse the JSON reply; drop malformed entries and already-rated titles."""
    text = text.strip()
    if text.startswith("```"):  # some models wrap JSON in a code fence
        text = text.split("\n", 1)[-1].rsplit("```", 1)[0]
    try:
        data = json.loads(text)
        raw = data["picks"]
    except (json.JSONDecodeError, KeyError, TypeError) as e:
        raise RecommenderError("The AI model returned an unreadable reply") from e
    rated_lower = {t.lower() for t in (rated or set())}
    picks = []
    for item in raw:
        try:
            pick = Pick(str(item["title"]).strip(), int(item["year"]), str(item["reason"]).strip())
        except (KeyError, TypeError, ValueError):
            continue
        if pick.title and pick.title.lower() not in rated_lower:
            picks.append(pick)
    return picks


def _call_claude(user_prompt: str, client=None) -> str:
    model = os.environ.get("MOVIE_PICK_MODEL", DEFAULT_MODEL)
    try:
        client = client or anthropic.Anthropic()
        response = client.beta.messages.create(
            model=model,
            betas=[FALLBACK_BETA],
            fallbacks="default",
            max_tokens=8000,
            system=prompts.SYSTEM_PROMPT,
            messages=[{"role": "user", "content": user_prompt}],
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": PICKS_SCHEMA}},
        )
    except anthropic.AuthenticationError as e:
        raise RecommenderError("Invalid API key. Check ANTHROPIC_API_KEY.") from e
    except anthropic.RateLimitError as e:
        raise RecommenderError("Rate limited by the API. Try again shortly.") from e
    except anthropic.APIConnectionError as e:
        raise RecommenderError("Could not reach the API. Check your network.") from e
    except anthropic.APIStatusError as e:
        raise RecommenderError(f"API error ({e.status_code}): {e.message}") from e
    except Exception as e:  # e.g. no credentials configured at all
        raise RecommenderError(f"Could not call Claude: {e}. Is ANTHROPIC_API_KEY set?") from e

    if response.stop_reason == "refusal":
        # Only reached when the fallback model declined too.
        raise RecommenderError("Claude declined this request. Try rephrasing it.")
    if response.stop_reason == "max_tokens":
        raise RecommenderError("Claude's reply was cut off. Try asking for fewer movies.")
    return next((b.text for b in response.content if b.type == "text"), "")


def gemini_error_message(code, message: str, model: str) -> str:
    message = (message or "")[:200]
    if code in (401, 403) or "api key" in message.lower():
        return "Gemini rejected the key. Check GEMINI_API_KEY."
    if code == 404:
        return (f"Gemini model '{model}' was not found. "
                "Set MOVIE_PICK_GEMINI_MODEL to a model listed in Google AI Studio.")
    if code == 429:
        return "Gemini rate limit or free-tier quota reached. Wait a while, or check your quota in AI Studio."
    return f"Gemini error ({code}): {message}"


def _call_gemini(user_prompt: str, client=None) -> str:
    model = os.environ.get("MOVIE_PICK_GEMINI_MODEL", DEFAULT_GEMINI_MODEL)
    try:
        from google import genai
        from google.genai import errors, types
    except ImportError as e:
        raise RecommenderError("Gemini support needs the google-genai package: pip install -e .") from e
    try:
        client = client or genai.Client()  # reads GEMINI_API_KEY from the environment
        response = client.models.generate_content(
            model=model,
            contents=user_prompt,
            config=types.GenerateContentConfig(
                system_instruction=prompts.SYSTEM_PROMPT + GEMINI_FORMAT_NOTE,
                response_mime_type="application/json",
                max_output_tokens=8000,
            ),
        )
    except errors.APIError as e:
        raise RecommenderError(gemini_error_message(e.code, e.message, model)) from e
    except Exception as e:  # e.g. no key configured at all
        raise RecommenderError(f"Could not call Gemini: {e}. Is GEMINI_API_KEY set?") from e
    text = getattr(response, "text", None)
    if not text:
        raise RecommenderError("Gemini returned no text (it may have blocked the request). Try rephrasing.")
    return text


def list_gemini_models(client=None) -> list[str]:
    """Names of Gemini models this key can use for text generation."""
    try:
        from google import genai
        from google.genai import errors
    except ImportError as e:
        raise RecommenderError("Gemini support needs the google-genai package: pip install -e .") from e
    try:
        client = client or genai.Client()
        models = list(client.models.list())
    except errors.APIError as e:
        raise RecommenderError(gemini_error_message(e.code, e.message, "")) from e
    except Exception as e:
        raise RecommenderError(f"Could not call Gemini: {e}. Is GEMINI_API_KEY set?") from e
    return sorted(
        m.name.removeprefix("models/")
        for m in models
        if m.name and "generateContent" in (m.supported_actions or [])
    )


def has_key(name: str) -> bool:
    if name == "claude":
        return bool(os.environ.get("ANTHROPIC_API_KEY"))
    return bool(os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"))


CALLS = {"claude": lambda prompt, client: _call_claude(prompt, client),
         "gemini": lambda prompt, client: _call_gemini(prompt, client)}


def _ask_one(name: str, user_prompt: str, rated: set[str], client) -> list[Pick]:
    picks = parse_picks(CALLS[name](user_prompt, client), rated)
    for p in picks:
        p.sources = [LABELS[name]]
    return picks


def _key(pick: Pick) -> str:
    return normalize(pick.title)


def merge(lists: list[list[Pick]]) -> list[Pick]:
    """Merge ranked pick lists from several models into one ranked list.

    A title counts as the same when its normalized title matches and the years are within 1.
    Titles picked by more models come first; ties go by average position (best first), so
    the rest interleave. The reason kept is the one from the model that ranked it highest.
    """
    merged: list[tuple[Pick, list[float]]] = []
    for picks in lists:
        n = max(len(picks), 1)
        for i, pick in enumerate(picks):
            pos = i / n
            for existing, positions in merged:
                if _key(existing) == _key(pick) and abs(existing.year - pick.year) <= 1:
                    if pos < min(positions):
                        existing.reason = pick.reason
                    positions.append(pos)
                    existing.sources = existing.sources + [s for s in pick.sources
                                                           if s not in existing.sources]
                    break
            else:
                merged.append((Pick(pick.title, pick.year, pick.reason, list(pick.sources)), [pos]))
    merged.sort(key=lambda item: (-len(item[1]), sum(item[1]) / len(item[1])))
    return [pick for pick, _ in merged]


def _ask(user_prompt: str, rated: set[str], client=None, ai: str | None = None,
         notes: list[str] | None = None) -> list[Pick]:
    """Ask one provider, or with 'both' ask Claude and Gemini in parallel and merge.

    With 'both', `client` may be a dict {"claude": ..., "gemini": ...} (tests). A provider
    with no key (and no client) is skipped; if one fails the other's picks are used and the
    failure goes into `notes`. Only when none is usable or all fail is an error raised.
    """
    name = provider(ai)
    if name != "both":
        return _ask_one(name, user_prompt, rated, client)

    clients = client if isinstance(client, dict) else {}
    usable = [n for n in ("claude", "gemini") if n in clients or has_key(n)]
    if not usable:
        raise RecommenderError("No AI key found. Set ANTHROPIC_API_KEY or GEMINI_API_KEY in .env.")
    if notes is not None and len(usable) == 1:
        missing = "ANTHROPIC_API_KEY" if usable == ["gemini"] else "GEMINI_API_KEY"
        notes.append(f"Only {LABELS[usable[0]]} was asked ({missing} is not set).")
    with ThreadPoolExecutor(max_workers=len(usable)) as pool:
        futures = {n: pool.submit(_ask_one, n, user_prompt, rated, clients.get(n)) for n in usable}
    lists, errors = [], []
    for n, future in futures.items():
        try:
            lists.append(future.result())
        except RecommenderError as e:
            errors.append(f"{LABELS[n]}: {e}")
    if not lists:
        raise RecommenderError("All AI providers failed. " + " ".join(errors))
    if notes is not None:
        notes.extend(f"{e} Showing the other model's picks only." for e in errors)
    return merge(lists)


def suggest(request: str, ratings: dict[str, int], count: int = 5, client=None,
            media: str = "movie", other_ratings: dict[str, int] | None = None,
            ai: str | None = None, notes: list[str] | None = None) -> list[Pick]:
    """Ask for `count` movies (or TV shows with media='tv'). `ratings` are of the same media."""
    prompt = prompts.SUGGEST_TEMPLATE.format(
        count=count, request=request, noun=prompts.NOUNS[media],
        ratings=prompts.ratings_block(ratings, media, other_ratings),
    )
    return _ask(prompt, set(ratings), client, ai, notes)


def for_you(ratings: dict[str, int], count: int = 5, client=None, media: str = "movie",
            other_ratings: dict[str, int] | None = None, ai: str | None = None,
            notes: list[str] | None = None) -> list[Pick]:
    """No request: ask for titles that fit the user's taste, judged from their ratings."""
    if not ratings and not other_ratings:
        raise RecommenderError("Rate a few titles first (Ratings tab or `movie-pick rate`); "
                               "'For you' picks come only from your ratings.")
    prompt = prompts.FOR_YOU_TEMPLATE.format(
        count=count, noun=prompts.NOUNS[media],
        ratings=prompts.ratings_block(ratings, media, other_ratings),
    )
    return _ask(prompt, set(ratings), client, ai, notes)


def similar(title: str, ratings: dict[str, int], count: int = 5, client=None,
            media: str = "movie", other_ratings: dict[str, int] | None = None,
            ai: str | None = None, notes: list[str] | None = None) -> list[Pick]:
    prompt = prompts.SIMILAR_TEMPLATE.format(
        count=count, title=title, noun=prompts.NOUNS[media],
        ratings=prompts.ratings_block(ratings, media, other_ratings),
    )
    return _ask(prompt, set(ratings) | {title}, client, ai, notes)

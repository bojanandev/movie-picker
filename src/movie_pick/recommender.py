"""Ask an AI model (Claude or Gemini) for movie recommendations and parse the JSON reply."""
import json
import os
from dataclasses import dataclass

import anthropic

from . import prompts

DEFAULT_MODEL = "claude-sonnet-5-5"
# Alias for Google's newest Flash model. Override with MOVIE_PICK_GEMINI_MODEL if it is
# missing or has no free quota on your account.
DEFAULT_GEMINI_MODEL = "gemini-flash-latest"
PROVIDERS = ("claude", "gemini")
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


def provider() -> str:
    name = os.environ.get("MOVIE_PICK_PROVIDER", "claude").strip().lower() or "claude"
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


def _ask(user_prompt: str, rated: set[str], client=None) -> list[Pick]:
    call = _call_gemini if provider() == "gemini" else _call_claude
    return parse_picks(call(user_prompt, client), rated)


def suggest(request: str, ratings: dict[str, int], count: int = 5, client=None,
            media: str = "movie", other_ratings: dict[str, int] | None = None) -> list[Pick]:
    """Ask for `count` movies (or TV shows with media='tv'). `ratings` are of the same media."""
    prompt = prompts.SUGGEST_TEMPLATE.format(
        count=count, request=request, noun=prompts.NOUNS[media],
        ratings=prompts.ratings_block(ratings, media, other_ratings),
    )
    return _ask(prompt, set(ratings), client)


def similar(title: str, ratings: dict[str, int], count: int = 5, client=None,
            media: str = "movie", other_ratings: dict[str, int] | None = None) -> list[Pick]:
    prompt = prompts.SIMILAR_TEMPLATE.format(
        count=count, title=title, noun=prompts.NOUNS[media],
        ratings=prompts.ratings_block(ratings, media, other_ratings),
    )
    return _ask(prompt, set(ratings) | {title}, client)

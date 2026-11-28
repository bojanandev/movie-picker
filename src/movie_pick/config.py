"""App folder lookup and a minimal .env loader. Real environment variables always win."""
import os
import re
from pathlib import Path


def app_dir() -> Path:
    """Project root for a source checkout; ~/.movie-pick for a regular install."""
    root = Path(__file__).resolve().parents[2]
    return root if (root / "pyproject.toml").is_file() else Path.home() / ".movie-pick"


def env_path() -> Path:
    override = os.environ.get("MOVIE_PICK_ENV_FILE")
    return Path(override) if override else app_dir() / ".env"


def parse_env(text: str) -> dict[str, str]:
    values = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip().removeprefix("export ").strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        else:
            value = re.split(r"\s+#", value, maxsplit=1)[0].strip()  # inline comment
        if key:
            values[key] = value
    return values


def load_env(path: Path | None = None) -> list[str]:
    """Load KEY=VALUE pairs into os.environ without overriding existing ones.

    Empty values (placeholders) are skipped. Returns the names that were set
    (never the values).
    """
    path = path or env_path()
    if not path.is_file():
        return []
    loaded = []
    for key, value in parse_env(path.read_text(encoding="utf-8-sig")).items():
        if value and key not in os.environ:
            os.environ[key] = value
            loaded.append(key)
    return loaded

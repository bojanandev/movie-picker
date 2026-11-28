"""PostToolUse hook: run the test suite after Claude edits a Python or template file.

Claude Code passes the tool call as JSON on stdin. If the tests fail, the hook exits with
code 2 and prints the failure summary to stderr, which Claude Code feeds back to Claude so
it can fix the break straight away. Passing tests stay silent.
"""
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WATCHED = {".py", ".html", ".toml"}


def main() -> int:
    try:
        event = json.load(sys.stdin)
    except json.JSONDecodeError:
        return 0
    path = (event.get("tool_input") or {}).get("file_path") or ""
    if Path(path).suffix.lower() not in WATCHED:
        return 0
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-x", "--no-header", "-p", "no:cacheprovider"],
        cwd=ROOT, capture_output=True, text=True,
    )
    if result.returncode in (0, 5):  # 5 = no tests collected
        return 0
    tail = "\n".join(result.stdout.strip().splitlines()[-30:])
    print(f"pytest failed after editing {path}:\n{tail}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())

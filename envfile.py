"""Load settings from a `.env` file in the repo root (or the file named by ENV_FILE) into os.environ.

Values already in the environment win. Plain `KEY=value` lines; `#` comments and blank lines are ignored.
"""
import os

ROOT = os.path.dirname(os.path.abspath(__file__))


def load(path: str | None = None) -> None:
    path = path or os.environ.get("ENV_FILE") or os.path.join(ROOT, ".env")
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))

"""Dependency-free ``.env`` loader for the MicroLens AI service.

Reads ``KEY=VALUE`` lines from a ``.env`` file, ignoring blank lines
and ``#`` comments, stripping matching single/double quotes, and
never overwriting a variable that is already set in the environment
(exported keys always win over ``.env``).

Lookup order (first file found wins): ``.env`` in the current working
directory, then ``.env`` in the project root (the parent of
``ai-service/``), then ``.env`` inside ``ai-service/`` itself. If no
file exists, this is a no-op. Set ``MICROLENS_NO_DOTENV=1`` to skip
loading entirely — the test suite sets this so tests never pick up a
real key from a developer's ``.env``.
"""

from __future__ import annotations

import os
from pathlib import Path

LLM_KEYS = ("GEMINI_API_KEY", "NVIDIA_API_KEY", "GROQ_API_KEY")


def _parse_line(line: str) -> tuple[str, str] | None:
    line = line.strip()
    if not line or line.startswith("#"):
        return None
    if line.startswith("export "):
        line = line[len("export "):].strip()
    if "=" not in line:
        return None
    key, value = line.split("=", 1)
    key = key.strip()
    value = value.strip()
    if not key:
        return None
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        value = value[1:-1]
    return key, value


def find_dotenv() -> Path | None:
    candidates = [
        Path.cwd() / ".env",
        Path(__file__).resolve().parents[2] / ".env",
        Path(__file__).resolve().parents[1] / ".env",
    ]
    seen: set[Path] = set()
    for candidate in candidates:
        if candidate in seen:
            continue
        seen.add(candidate)
        if candidate.is_file():
            return candidate
    return None


def load_dotenv(path: str | Path | None = None) -> dict[str, str]:
    """Load ``.env`` into ``os.environ`` (existing vars win).

    Returns the dict of variables actually set from the file.
    """
    if os.environ.get("MICROLENS_NO_DOTENV"):
        return {}
    dotenv_path = Path(path) if path is not None else find_dotenv()
    if dotenv_path is None or not dotenv_path.is_file():
        return {}
    loaded: dict[str, str] = {}
    for line in dotenv_path.read_text(encoding="utf-8").splitlines():
        parsed = _parse_line(line)
        if parsed is None:
            continue
        key, value = parsed
        if key not in os.environ:
            os.environ[key] = value
            loaded[key] = value
    return loaded


def llm_keys_present() -> list[str]:
    return [key for key in LLM_KEYS if os.environ.get(key)]

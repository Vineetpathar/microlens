"""Test the dependency-free .env loader: run with the venv python,
from microlens-starter/.

    python ai-service/test_dotenv.py

No network, no real key: the loader is exercised against a temp
.env file with fake values only.
"""

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.dotenv import find_dotenv, load_dotenv, llm_keys_present  # noqa: E402


def main():
    # Parsing: comments, blanks, quotes, export prefix, values with =.
    with tempfile.TemporaryDirectory() as tmp:
        env_file = Path(tmp) / ".env"
        env_file.write_text(
            "# a comment\n"
            "\n"
            "GEMINI_API_KEY=test-key-123\n"
            "NVIDIA_API_KEY='quoted-key'\n"
            'GROQ_API_KEY="double-quoted"\n'
            "export DATABASE_URL=postgres://localhost:5432/x?y=1\n"
            "BADLINE\n"
            "=novalue\n",
            encoding="utf-8",
        )
        for key in ("GEMINI_API_KEY", "NVIDIA_API_KEY", "GROQ_API_KEY", "DATABASE_URL"):
            os.environ.pop(key, None)
        loaded = load_dotenv(env_file)
        assert loaded["GEMINI_API_KEY"] == "test-key-123", loaded
        assert loaded["NVIDIA_API_KEY"] == "quoted-key", loaded
        assert loaded["GROQ_API_KEY"] == "double-quoted", loaded
        assert loaded["DATABASE_URL"] == "postgres://localhost:5432/x?y=1", loaded
        assert "BADLINE" not in loaded and "" not in loaded, loaded
        print("OK parsing: comments/blanks/quotes/export/values-with-= handled")

        # Existing env vars win over .env.
        os.environ["GEMINI_API_KEY"] = "exported-wins"
        loaded2 = load_dotenv(env_file)
        assert os.environ["GEMINI_API_KEY"] == "exported-wins", loaded2
        assert "GEMINI_API_KEY" not in loaded2, loaded2
        print("OK precedence: exported variable wins over .env")
        os.environ.pop("GEMINI_API_KEY", None)

        # No file -> no-op, no crash.
        assert load_dotenv(Path(tmp) / "missing.env") == {}
        print("OK missing file: no-op")

        # Guard: MICROLENS_NO_DOTENV skips loading.
        os.environ["MICROLENS_NO_DOTENV"] = "1"
        assert load_dotenv(env_file) == {}
        del os.environ["MICROLENS_NO_DOTENV"]
        print("OK guard: MICROLENS_NO_DOTENV=1 skips loading")

        # llm_keys_present reflects the environment.
        for key in ("GEMINI_API_KEY", "NVIDIA_API_KEY", "GROQ_API_KEY"):
            os.environ.pop(key, None)
        os.environ["GROQ_API_KEY"] = "x"
        assert llm_keys_present() == ["GROQ_API_KEY"], llm_keys_present()
        os.environ.pop("GROQ_API_KEY", None)
        assert llm_keys_present() == []
        print("OK llm_keys_present")

    # find_dotenv finds a .env in the project root when run from there.
    assert find_dotenv() is None or find_dotenv().name == ".env"
    print("All .env loader tests passed.")


if __name__ == "__main__":
    main()

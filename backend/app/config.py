"""Settings, read from a .env file. Secrets live only there (AGENTS.md ground rule 2).

The .env can sit in backend/ (preferred) or in the repo root; if both exist, backend/.env
wins for any setting it has. Real environment variables win over both.
"""

from functools import lru_cache
from pathlib import Path

from pydantic import ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_DIR = BACKEND_DIR.parent
# Later files win. Missing files are skipped.
ENV_FILES = (REPO_DIR / ".env", BACKEND_DIR / ".env")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ENV_FILES,
        env_file_encoding="utf-8",
        extra="ignore",
        # Keep secret values out of validation error messages.
        hide_input_in_errors=True,
    )

    database_url: str

    # Only needed by the embedding and search scripts, so the API starts without it.
    gemini_api_key: str | None = None
    gemini_model: str | None = None
    embedding_model: str = "gemini-embedding-2"
    embedding_dim: int = 768

    # Public SAU catalog. catoid 10 = the 2026-27 undergraduate catalog; change it here only.
    catalog_base_url: str = "https://catalog.saumag.edu"
    catalog_catoid: int = 10
    # Never request faster than this, even if robots.txt allows it. robots.txt asks for 120 s.
    catalog_min_delay_seconds: float = 120.0
    # Refresh public data in the background on startup when the last good run is older.
    public_refresh_on_startup: bool = True
    public_refresh_max_age_days: int = 7
    # Course descriptions change once a catalog year, so by default a refresh reuses the
    # saved raw catalog text (no requests). Set true to crawl course pages again, e.g.
    # after changing catalog_catoid to a new year.
    course_info_crawl: bool = False
    # Degree maps come from SAU's main site: its program pages copy the catalog curriculum
    # and are open, while the catalog's own program pages sit behind bot protection.
    # Its robots.txt sets no crawl delay; we wait this long between pages anyway.
    saumag_base_url: str = "https://www.saumag.edu"
    degree_maps_delay_seconds: float = 30.0

    # Origins allowed to call the API with the session cookie (CORS), comma-separated.
    # The default is the React dev server (Vite, port 8443). Never "*" (ground rule 9).
    frontend_origins: str = "http://localhost:8443,http://127.0.0.1:8443"

    # The backend's developer pages (/dev, /dev/lab). On for teammates; set DEV_PAGES=false for
    # the demo so nothing but the product answers. Even when on, their data needs a sign-in.
    dev_pages: bool = True

    # Demo mode (Phase 5): the Dec 7 demo must work even if SAU's sites, Duo or the Wi-Fi fail.
    # On: no requests to SAU at startup, Connect mySAU uses the data already saved on this
    # laptop (no browser, no sign-in), and Flow answers the scripted demo prompts from saved
    # answers if Gemini can't be reached. Everything else works exactly as usual.
    demo_mode: bool = False

    # mySAU connect (Phase 4). true = the sign-in window closes as soon as the student is signed in
    # and the exports run headless. Off until it's verified with a live SAU sign-in; off = the
    # one-visible-window flow tested live on Nov 24.
    mysau_headless_scrape: bool = False

    # Flow (Phase 2). The system prompt version: a file backend/prompts/flow_system_<version>.md.
    flow_prompt_version: str = "v2"
    # One JSON line per Flow turn and guardrail trigger, content-free (app/guardrails.py).
    # Relative to backend/; empty = don't write the file (the log lines still go to the console).
    flow_event_log: str = "logs/flow_events.jsonl"
    # Who Flow points a student in crisis to, beside 988. Put SAU Counseling Services' verified
    # phone number and location here; the default names them without guessing a number.
    counseling_contact: str = "SAU Counseling Services on campus (contact details are on saumag.edu)"

    @property
    def cors_origins(self) -> list[str]:
        """frontend_origins as a list. A "*" entry is dropped: credentials need exact origins."""
        return [o.strip().rstrip("/") for o in self.frontend_origins.split(",") if o.strip() and o.strip() != "*"]


class MissingSettings(RuntimeError):
    """A required setting isn't in the .env file. The message says what to do."""


def load_settings(env_files=ENV_FILES) -> Settings:
    try:
        return Settings(_env_file=env_files)
    except ValidationError as error:
        missing = [str(e["loc"][0]).upper() for e in error.errors() if e["type"] == "missing"]
        names = ", ".join(missing) or "A setting"
        raise MissingSettings(
            f"{names} is missing. Put your .env file in backend/.env (or the Flowsaic folder), "
            "starting from backend/.env.example, and check it isn't named .env.txt. "
            "setup.cmd checks all of this for you."
        ) from None


@lru_cache  # read .env once, then reuse; restart the server after changing .env
def get_settings() -> Settings:
    return load_settings()

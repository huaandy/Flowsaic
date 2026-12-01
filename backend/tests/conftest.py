import os

# Tests never need a real database or real keys. This lets them run without a .env file.
os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://test:test@localhost:5433/test")
# Never scrape the real catalog from a test.
os.environ["PUBLIC_REFRESH_ON_STARTUP"] = "false"
# Tests never write the Flow event log file (tests that check it point it at a temp folder).
os.environ["FLOW_EVENT_LOG"] = ""
# Tests always run against the current prompt unless they ask for another one.
os.environ.pop("FLOW_PROMPT_VERSION", None)

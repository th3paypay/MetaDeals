import asyncio
import json
import os
import tempfile
from pathlib import Path

import pytest

# Isolated settings before any app import.
_base_url = os.environ.get("DATABASE_URL", "postgresql+asyncpg://cardscout:cardscout@db:5432/cardscout")
TEST_DB = "cardscout_test"
os.environ["DATABASE_URL"] = _base_url.rsplit("/", 1)[0] + "/" + TEST_DB
os.environ["JWT_SECRET"] = "test-secret-" + "x" * 32
os.environ["ADMIN_USERNAME"] = "admin"
os.environ["ADMIN_PASSWORD"] = "test-admin-password"
os.environ["ANTHROPIC_API_KEY"] = ""
os.environ["TELEGRAM_BOT_TOKEN"] = ""  # tests never post to the real group
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="cardscout-test-")
# Model routing off by default in tests (no local model, no Claude); tests opt in with mocks.
os.environ["LOCAL_VLM_URL"] = ""
os.environ["EMBED_URL"] = ""
os.environ["PROGRESSIVE_RESULTS"] = "false"
os.environ["TCGCSV_ENABLED"] = "false"  # no daily download in tests  # tests see the full result synchronously unless they opt in
os.environ["CLAUDE_MODE"] = "cli"
os.environ["CLAUDE_CLI_TOKEN_FILE"] = "/nonexistent/claude_token"
# Never let tests see the real eBay secrets mounted at /run/secrets (only test_live opts in).
os.environ["EBAY_SECRETS_FILE"] = "/nonexistent/ebay.json"
for k in ("EBAY_CLIENT_ID", "EBAY_CLIENT_SECRET", "PRICECHARTING_TOKEN"):
    os.environ[k] = ""

FIXTURES = Path(__file__).parent / "fixtures"


def fixture_json(name: str):
    return json.loads((FIXTURES / name).read_text())


async def _ensure_database() -> None:
    import asyncpg

    dsn = _base_url.replace("postgresql+asyncpg", "postgresql").rsplit("/", 1)[0] + "/postgres"
    conn = await asyncpg.connect(dsn)
    try:
        exists = await conn.fetchval("SELECT 1 FROM pg_database WHERE datname=$1", TEST_DB)
        if not exists:
            await conn.execute(f'CREATE DATABASE "{TEST_DB}"')
    finally:
        await conn.close()


@pytest.fixture(scope="session")
async def db_ready():
    await _ensure_database()
    from app.db import Base, engine, init_db

    async with engine().begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await init_db()
    yield
    await engine().dispose()


@pytest.fixture
async def client(db_ready):
    import httpx

    from app.main import app

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield c


@pytest.fixture
async def device_token(db_ready):
    from app.db import sessionmaker
    from app.security import create_api_token

    async with sessionmaker()() as db:
        _, raw = await create_api_token(db, "pytest device")
    return raw


@pytest.fixture
def auth(device_token):
    return {"Authorization": f"Bearer {device_token}"}


@pytest.fixture
def claude_key():
    """Turn the Claude integration on (with mocked HTTP) for one test."""
    from app.config import get_settings
    from app.services import claude

    os.environ["ANTHROPIC_API_KEY"] = "sk-ant-test-mock"
    os.environ["CLAUDE_MODE"] = "api"
    get_settings.cache_clear()
    claude._client = None
    yield
    os.environ["ANTHROPIC_API_KEY"] = ""
    os.environ["CLAUDE_MODE"] = "cli"
    get_settings.cache_clear()
    claude._client = None


@pytest.fixture
def tcgdex_mock():
    """Offline TCGdex + FX using recorded fixtures (see fixtures/README.md)."""
    import httpx
    import respx

    from app.services import catalog, pricing

    catalog._card_cache.clear()
    catalog._set_cache.clear()
    pricing._fx_cache.clear()
    with respx.mock(assert_all_called=False) as m:
        base = "https://api.tcgdex.net/v2/en"
        m.get(f"{base}/cards", params={"name": "Charizard"}).mock(return_value=httpx.Response(200, json=fixture_json("search_charizard_4.json")))
        m.get(f"{base}/cards/base1-4").mock(return_value=httpx.Response(200, json=fixture_json("card_base1-4.json")))
        for sid in ("base1", "base4", "ex14", "base5"):
            m.get(f"{base}/sets/{sid}").mock(return_value=httpx.Response(200, json=fixture_json(f"set_{sid}.json")))
        m.get(url__regex=rf"{base}/sets/.*").mock(return_value=httpx.Response(404, json={}))
        m.get(url__regex=rf"{base}/cards/.*").mock(return_value=httpx.Response(404, json={}))
        m.get(url__startswith="https://api.frankfurter.dev").mock(
            return_value=httpx.Response(200, json={"base": "EUR", "date": "2026-12-01", "rates": {"USD": 1.09}}))
        yield m

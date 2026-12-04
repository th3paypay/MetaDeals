import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles

from .config import get_settings
from .db import init_db
from .services import tcgcsv
from .routers import admin, api, chat, items, life, listings
from .services import http

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("cardscout")
STATIC = Path(__file__).parent / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    s = get_settings()
    if not s.jwt_secret or not s.admin_password:
        raise RuntimeError("JWT_SECRET and ADMIN_PASSWORD must be set (run scripts/setup.sh)")
    await init_db()
    warm = asyncio.create_task(_warm_up())  # vLLM's first request is slow; pay that cost at startup, not on a scan
    tcgcsv.ensure_fresh()  # daily TCGplayer price dump, in the background
    log.info("Card Scout ready; Claude %s", "configured" if s.anthropic_api_key else "NOT configured")
    yield
    warm.cancel()
    await http.close()


async def _warm_up() -> None:
    import io

    from PIL import Image

    from .services import local_llm, matcher

    img = Image.new("RGB", (320, 448), (200, 60, 40))
    buf = io.BytesIO()
    img.save(buf, "JPEG")
    for _ in range(30):
        try:
            if await local_llm.available():
                await local_llm.chat([{"role": "user", "content": [local_llm._image_part(buf.getvalue()),
                                                                     {"type": "text", "text": "Say ok."}]}], max_tokens=4)
                if await matcher.available():
                    await matcher.detect(buf.getvalue())
                    matcher._load_index()
                log.info("local models warmed up")
                return
        except Exception:
            pass
        await asyncio.sleep(10)


app = FastAPI(title="Card Scout", version="1.0.0", lifespan=lifespan)
app.include_router(api.router)
app.include_router(admin.router)
app.include_router(listings.router)
app.include_router(items.router)
app.include_router(life.router)
app.include_router(chat.router)
app.mount("/sim", StaticFiles(directory=STATIC / "sim", html=True), name="sim")
app.mount("/admin", StaticFiles(directory=STATIC / "admin", html=True), name="admin")


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("X-Frame-Options", "DENY")
    return response


@app.get("/", include_in_schema=False)
async def root():
    return RedirectResponse("/sim/")

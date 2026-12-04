import io
import time
from collections import defaultdict

import qrcode
import qrcode.image.svg
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import get_settings
from ..db import get_db
from ..models import ApiToken, Scan, ScanSession
from ..security import ADMIN_COOKIE, check_admin_password, create_api_token, issue_admin_jwt, require_admin
from ..services import claude_cli, ebay

router = APIRouter(prefix="/admin/api", tags=["admin"])
_failures: dict[str, list[float]] = defaultdict(list)


class LoginIn(BaseModel):
    username: str
    password: str


class TokenIn(BaseModel):
    label: str


@router.post("/login")
async def login(body: LoginIn, request: Request, response: Response):
    ip = request.client.host if request.client else "?"
    now = time.time()
    _failures[ip] = [t for t in _failures[ip] if now - t < 900]
    if len(_failures[ip]) >= 10:
        raise HTTPException(429, "Too many failed logins; wait 15 minutes")
    if not check_admin_password(body.username, body.password):
        _failures[ip].append(now)
        raise HTTPException(401, "Wrong username or password")
    s = get_settings()
    response.set_cookie(ADMIN_COOKIE, issue_admin_jwt(), httponly=True, samesite="lax",
                        max_age=s.session_ttl_hours * 3600, secure=request.url.scheme == "https")
    return {"ok": True}


@router.post("/logout")
async def logout(response: Response):
    response.delete_cookie(ADMIN_COOKIE)
    return {"ok": True}


@router.get("/me")
async def me(admin: str = Depends(require_admin)):
    return {"username": admin}


@router.get("/stats")
async def stats(admin: str = Depends(require_admin), db: AsyncSession = Depends(get_db)):
    total = (await db.execute(select(func.count(Scan.id)))).scalar_one()
    by_verdict = dict((await db.execute(select(Scan.verdict, func.count()).group_by(Scan.verdict))).all())
    by_status = dict((await db.execute(select(Scan.status, func.count()).group_by(Scan.status))).all())
    avg_ms = (await db.execute(select(func.avg(Scan.duration_ms)))).scalar_one()
    sessions = (await db.execute(select(func.count(ScanSession.id)))).scalar_one()
    return {"scans": total, "sessions": sessions, "by_verdict": {k or "none": v for k, v in by_verdict.items()},
            "by_status": by_status, "avg_duration_ms": int(avg_ms) if avg_ms else None}


def route_summary(results: list[dict]) -> dict:
    """Which brain did the work, and how long it took, per scan kind. Pure function over stored scan results."""
    import statistics

    kinds: dict[str, dict] = {}
    for r in results:
        kind = r.get("kind") or "single"
        route = (r.get("identification") or {}).get("route") or r.get("route") or []
        used_claude = any(str(x).startswith("claude") and "failed" not in str(x) for x in route)
        ms = (r.get("timings_ms") or {}).get("total")
        k = kinds.setdefault(kind, {"n": 0, "claude": 0, "ms": []})
        k["n"] += 1
        k["claude"] += used_claude
        if ms:
            k["ms"].append(ms)
    out = {}
    for kind, k in sorted(kinds.items(), key=lambda kv: -kv[1]["n"]):
        out[kind] = {"scans": k["n"], "local_only_pct": round(100 * (k["n"] - k["claude"]) / k["n"]),
                     "claude_pct": round(100 * k["claude"] / k["n"]),
                     "p50_s": round(statistics.median(k["ms"]) / 1000, 2) if k["ms"] else None,
                     "avg_s": round(sum(k["ms"]) / len(k["ms"]) / 1000, 2) if k["ms"] else None}
    return out


@router.get("/routing")
async def routing(days: int = 7, admin: str = Depends(require_admin), db: AsyncSession = Depends(get_db)):
    """Local vs Claude share and latency for scans and Everyday answers over the last `days`, plus gate history."""
    import json
    from datetime import datetime, timedelta, timezone

    from ..models import LifeTurn

    since = datetime.now(timezone.utc) - timedelta(days=max(1, min(days, 90)))
    rows = (await db.execute(select(Scan.result).where(Scan.created_at >= since).order_by(Scan.created_at.desc()).limit(2000))).scalars()
    scans_ = route_summary([r for r in rows if r])
    life_rows = (await db.execute(select(LifeTurn.source, func.count(), func.avg(LifeTurn.secs))
                                  .where(LifeTurn.created_at >= since).group_by(LifeTurn.source))).all()
    life = {(src or "none"): {"answers": n, "avg_s": round(avg, 2) if avg else None} for src, n, avg in life_rows}
    history = []
    try:
        with open(get_settings().gate_history_file) as f:
            history = [json.loads(line) for line in f if line.strip()][-20:]
    except (OSError, ValueError):
        pass
    return {"days": days, "scans": scans_, "everyday": life, "gate_history": list(reversed(history))}


@router.get("/scans")
async def scans(limit: int = 50, q: str | None = None, admin: str = Depends(require_admin), db: AsyncSession = Depends(get_db)):
    stmt = select(Scan).order_by(Scan.created_at.desc()).limit(min(limit, 500))
    if q:
        stmt = stmt.where(Scan.card_name.ilike(f"%{q}%"))
    rows = (await db.execute(stmt)).scalars()
    return [{
        "id": s.id, "created_at": s.created_at.isoformat(), "source": s.source, "status": s.status,
        "card_name": s.card_name, "catalog_id": s.catalog_id, "verdict": s.verdict, "asking_price": s.asking_price,
        "reference_price_usd": s.reference_price_usd, "duration_ms": s.duration_ms, "session_id": s.session_id,
        "offer": (s.result or {}).get("offer"), "errors": (s.result or {}).get("errors", []),
        "method": ((s.result or {}).get("identification") or {}).get("method"),
    } for s in rows]


@router.get("/scans/{scan_id}")
async def scan_detail(scan_id: str, admin: str = Depends(require_admin), db: AsyncSession = Depends(get_db)):
    s = await db.get(Scan, scan_id)
    if not s:
        raise HTTPException(404)
    return s.result


@router.get("/tokens")
async def tokens(admin: str = Depends(require_admin), db: AsyncSession = Depends(get_db)):
    rows = (await db.execute(select(ApiToken).order_by(ApiToken.created_at.desc()))).scalars()
    return [{"id": t.id, "label": t.label, "prefix": t.prefix, "created_at": t.created_at.isoformat(),
             "last_used_at": t.last_used_at.isoformat() if t.last_used_at else None, "revoked": t.revoked} for t in rows]


def _qr_svg(data: str) -> str:
    img = qrcode.make(data, image_factory=qrcode.image.svg.SvgPathImage, box_size=10, border=2)
    buf = io.BytesIO()
    img.save(buf)
    return buf.getvalue().decode()


@router.post("/tokens")
async def create_token(body: TokenIn, request: Request, admin: str = Depends(require_admin), db: AsyncSession = Depends(get_db)):
    row, raw = await create_api_token(db, body.label.strip()[:120] or "device")
    base = str(request.base_url).rstrip("/")
    # Token travels in the URL fragment, which browsers never send to the server or write to logs.
    pair_url = f"{base}/sim/#token={raw}"
    return {"id": row.id, "label": row.label, "token": raw, "pair_url": pair_url, "qr_svg": _qr_svg(pair_url)}


@router.post("/tokens/{token_id}/revoke")
async def revoke(token_id: str, admin: str = Depends(require_admin), db: AsyncSession = Depends(get_db)):
    t = await db.get(ApiToken, token_id)
    if not t:
        raise HTTPException(404)
    t.revoked = True
    await db.commit()
    return {"ok": True}


@router.get("/integrations")
async def integrations(admin: str = Depends(require_admin)):
    s = get_settings()
    return [
        {"name": "Claude via subscription (claude -p)", "ok": claude_cli.available(),
         "detail": f"escalation + high-value review, {s.claude_cli_model}" if s.claude_mode == "cli" else f"mode {s.claude_mode}",
         "action": None if claude_cli.available() else "On the Spark run scripts/claude-login.sh (sign in, paste token; saved mode 600 and verified)."},
        {"name": "TCGdex catalog + TCGplayer/Cardmarket prices", "ok": True, "detail": "free, no key", "action": None},
        {"name": "pokemontcg.io (secondary catalog)", "ok": True, "detail": "key optional" + (" (set)" if s.pokemontcg_api_key else ""),
         "action": None},
        {"name": "eBay seller account (your store)", "ok": ebay.seller_configured(),
         "detail": f"writes {'on (APPROVE required)' if s.ebay_writes_enabled else 'OFF'}",
         "action": None if ebay.seller_configured() else "Put the eBay secrets JSON at ~/.config/cardscout/secrets/ebay.json (mode 600)."},
        {"name": "eBay active listings (Browse API)", "ok": ebay.configured() or bool(s.ebay_client_id), "detail": "live asks, not sales",
         "action": None if (ebay.configured() or s.ebay_client_id) else "Add eBay app keys."},
        {"name": "eBay sold listings (Marketplace Insights)", "ok": bool(s.ebay_client_id and s.ebay_marketplace_insights),
         "detail": "restricted API", "action": None if s.ebay_marketplace_insights else
         "Apply for Marketplace Insights access in the eBay developer portal; once approved set EBAY_MARKETPLACE_INSIGHTS=true."},
        {"name": "PriceCharting", "ok": bool(s.pricecharting_token), "detail": "paid",
         "action": None if s.pricecharting_token else "Optional: subscribe at pricecharting.com and set PRICECHARTING_TOKEN."},
    ]

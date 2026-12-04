"""Card catalog lookups against TCGdex (primary, free, no key) and pokemontcg.io (secondary)."""

import asyncio
import re
from difflib import SequenceMatcher

import httpx

from ..config import get_settings
from . import http

_set_cache: dict[str, dict] = {}
_card_cache: dict[str, dict] = {}
_card_at: dict[str, float] = {}
FRESH_TTL_S = 600  # a "fresh" record (live prices) younger than this is reused: prices don't move minute to minute


class CatalogError(Exception):
    pass


def _norm(s: str | None) -> str:
    s = (s or "").lower().replace("’", "'").replace("é", "e")
    return re.sub(r"[^a-z0-9' ]+", " ", s).strip()


def _num(s: str | None) -> str:
    """Normalise a collector number: '004' -> '4', 'TG05' -> 'tg05', 'SWSH050' -> 'swsh50'."""
    s = (s or "").strip().lower()
    m = re.match(r"^([a-z]*)0*(\d+)([a-z]*)$", s)
    if m:
        return f"{m.group(1)}{m.group(2)}{m.group(3)}"
    return s


_down_until = 0.0  # circuit breaker: after a connection/TLS failure, skip TCGdex for a while and use the fallbacks


def catalog_down() -> bool:
    import time

    return time.time() < _down_until


async def _get(url: str, params: dict | None = None) -> dict | list | None:
    global _down_until
    import time

    if catalog_down():
        raise CatalogError("catalog unreachable (circuit open)")
    for attempt in range(3):  # TCGdex occasionally answers 5xx; retry those with a short backoff
        try:
            r = await http.client().get(url, params=params)
        except (httpx.ConnectError, httpx.ConnectTimeout) as e:
            # can't connect at all (e.g. its TLS certificate expired): fail fast, open the circuit for 60 s
            _down_until = time.time() + 60
            raise CatalogError(f"catalog request failed: {e.__class__.__name__}") from e
        except httpx.HTTPError as e:
            if attempt == 2:
                raise CatalogError(f"catalog request failed: {e.__class__.__name__}") from e
            await asyncio.sleep(0.4 * (attempt + 1))
            continue
        if r.status_code >= 500 and attempt < 2:
            await asyncio.sleep(0.4 * (attempt + 1))
            continue
        if r.status_code == 404:
            return None
        if r.status_code >= 400:
            raise CatalogError(f"catalog returned HTTP {r.status_code}")
        return r.json()


async def get_set(set_id: str) -> dict | None:
    if set_id in _set_cache:
        return _set_cache[set_id]
    data = await _get(f"{get_settings().tcgdex_base}/sets/{set_id}")
    if data:
        data = {k: data.get(k) for k in ("id", "name", "cardCount", "releaseDate", "serie", "logo", "symbol")}
        _set_cache[set_id] = data
    return data


def _disk_path(catalog_id: str):
    from pathlib import Path

    d = Path(get_settings().data_dir) / "catalog_cache"
    d.mkdir(parents=True, exist_ok=True)
    return d / (re.sub(r"[^A-Za-z0-9._-]", "_", catalog_id) + ".json")


def _offline_record(catalog_id: str) -> dict | None:
    """Last known good TCGdex record from disk, else a minimal record from the local image index (no prices)."""
    import json
    import time

    f = _disk_path(catalog_id)
    if f.is_file():
        data = json.loads(f.read_text())
        data["_offline"] = {"source": "saved copy", "saved_at": time.strftime("%Y-%m-%d %H:%M", time.localtime(f.stat().st_mtime))}
        return data
    from . import matcher

    idx = matcher._load_index()
    m = next((x for x in (idx[1] if idx else []) if x["id"] == catalog_id), None)
    if not m:
        return None
    return {"id": m["id"], "localId": m["number"], "name": m["name"], "image": m["image"], "pricing": {},
            "set": {"id": catalog_id.rsplit("-", 1)[0], "name": None, "cardCount": {}},
            "_offline": {"source": "local index (no catalog record, no catalog prices)"}}


async def get_card(catalog_id: str, fresh: bool = False) -> dict | None:
    """Full TCGdex card record including live pricing. Every good response is saved to disk; when TCGdex is down
    (e.g. its certificate expired), the saved copy or the local index stands in, marked `_offline`."""
    import json

    import time

    if catalog_id in _card_cache and (not fresh or time.time() - _card_at.get(catalog_id, 0) < FRESH_TTL_S):
        return _card_cache[catalog_id]
    try:
        data = await _get(f"{get_settings().tcgdex_base}/cards/{catalog_id}")
    except CatalogError:
        data = _offline_record(catalog_id)
        if data is None:
            raise
        return data
    if data:
        _card_cache[catalog_id] = data
        _card_at[catalog_id] = time.time()
        try:
            _disk_path(catalog_id).write_text(json.dumps(data))
        except OSError:
            pass
    return data


def card_summary(card: dict) -> dict:
    s = card.get("set") or {}
    count = s.get("cardCount") or {}
    image = card.get("image")
    return {
        "name": card.get("name"),
        "set_name": s.get("name"),
        "set_id": s.get("id"),
        "number": card.get("localId"),
        "set_total": count.get("official"),
        "rarity": card.get("rarity"),
        "variant": None,
        "catalog_id": card.get("id"),
        "image_url": f"{image}/high.png" if image else None,
        "variants_available": card.get("variants"),
    }


def _score(cand: dict, set_info: dict | None, name: str, number: str | None, set_total: str | None, set_name: str | None) -> float:
    score = 0.0
    cn, qn = _norm(cand.get("name")), _norm(name)
    if cn == qn:
        score += 4
    elif qn and (qn in cn or cn in qn):
        score += 2
    else:
        score += 2 * SequenceMatcher(None, cn, qn).ratio()
    if number and _num(cand.get("localId")) == _num(number):
        score += 4
    if set_info:
        cc = set_info.get("cardCount") or {}
        if set_total and str(set_total).isdigit() and int(set_total) in (cc.get("official"), cc.get("total")):
            score += 3
        if set_name:
            score += 2 * SequenceMatcher(None, _norm(set_info.get("name")), _norm(set_name)).ratio()
    return score


def search_offline(name: str, number: str | None = None, limit: int = 8) -> list[dict]:
    """Name (+ number) search over the local image index, for when TCGdex is unreachable."""
    from . import matcher

    idx = matcher._load_index()
    if not idx:
        return []
    key = matcher._norm(name)
    hits = [m for m, nm in zip(idx[1], idx[2]) if nm == key] or [m for m, nm in zip(idx[1], idx[2]) if key and key in nm]
    if number:
        exact = [m for m in hits if _num(m["number"]) == _num(number)]
        hits = exact or hits
    return [{"catalog_id": m["id"], "name": m["name"], "number": m["number"], "set_id": m["id"].rsplit("-", 1)[0],
             "set_name": None, "set_total": None, "release_date": None, "image_url": m["image"] + "/high.png",
             "score": 8.0 if number and _num(m["number"]) == _num(number) else 4.0, "offline": True} for m in hits[:limit]]


async def search_cards(
    name: str,
    number: str | None = None,
    set_total: str | None = None,
    set_name: str | None = None,
    limit: int = 8,
) -> list[dict]:
    try:
        return await _search_online(name, number, set_total, set_name, limit)
    except CatalogError:
        hits = search_offline(name, number, limit)
        if not hits:
            raise
        return hits


async def _search_online(
    name: str,
    number: str | None = None,
    set_total: str | None = None,
    set_name: str | None = None,
    limit: int = 8,
) -> list[dict]:
    """Ranked catalog candidates. Each has catalog_id, name, set, number, set_total and a match score."""
    base = get_settings().tcgdex_base
    name = (name or "").strip()
    if not name:
        return []
    params = {"name": name}
    results = []
    if number:
        results = await _get(f"{base}/cards", {**params, "localId": number.lstrip("0") or number}) or []
        if not results and number != number.lstrip("0"):
            results = await _get(f"{base}/cards", {**params, "localId": number}) or []
    if not results:
        results = await _get(f"{base}/cards", params) or []
    if not results and " " in name:
        # e.g. "Charizard ex" printed as "Charizard-EX" in older sets
        results = await _get(f"{base}/cards", {"name": name.split(" ")[0]}) or []

    # Pre-rank by name/number before spending requests on set lookups.
    pre = sorted(results, key=lambda c: _score(c, None, name, number, None, None), reverse=True)[:16]
    set_ids = list({c["id"].rsplit("-", 1)[0] for c in pre})
    sets = await asyncio.gather(*(get_set(sid) for sid in set_ids), return_exceptions=True)
    set_map = {sid: s for sid, s in zip(set_ids, sets) if isinstance(s, dict)}

    ranked = []
    for c in pre:
        sid = c["id"].rsplit("-", 1)[0]
        info = set_map.get(sid)
        cc = (info or {}).get("cardCount") or {}
        ranked.append(
            {
                "catalog_id": c["id"],
                "name": c.get("name"),
                "number": c.get("localId"),
                "set_id": sid,
                "set_name": (info or {}).get("name"),
                "set_total": cc.get("official"),
                "release_date": (info or {}).get("releaseDate"),
                "image_url": f"{c['image']}/high.png" if c.get("image") else None,
                "score": round(_score(c, info, name, number, set_total, set_name), 3),
            }
        )
    ranked.sort(key=lambda r: r["score"], reverse=True)
    return ranked[:limit]


def match_confidence(ranked: list[dict], number: str | None, set_total: str | None, set_name: str | None = None) -> float:
    """Heuristic 0-1 confidence that ranked[0] is the right printing."""
    if not ranked:
        return 0.0
    top = ranked[0]["score"]
    second = ranked[1]["score"] if len(ranked) > 1 else 0.0
    max_score = 4 + (4 if number else 0) + (3 if set_total else 0) + (2 if set_name else 0)
    conf = min(1.0, top / max_score)
    if second and top - second < 0.5:
        conf *= 0.6  # several near-identical candidates (reprints)
    if not number:
        conf *= 0.6
    return round(conf, 2)


async def pokemontcg_card(catalog_id: str) -> dict | None:
    """Secondary source. IDs match TCGdex for most older sets; returns None when they don't."""
    s = get_settings()
    headers = {"X-Api-Key": s.pokemontcg_api_key} if s.pokemontcg_api_key else {}
    try:
        r = await http.client().get(f"{s.pokemontcg_base}/cards/{catalog_id}", headers=headers, timeout=10)
    except httpx.HTTPError:
        return None
    if r.status_code != 200:
        return None
    return r.json().get("data")

"""Run the glasses-like test sets through the Spark-only identification path (no Claude; no eBay for cards).

Runs INSIDE the api container, with the sets copied to /data/glasses_eval:
  docker compose cp eval/glasses_sim api:/data/glasses_eval/sim
  docker compose cp eval/glasses_real api:/data/glasses_eval/real
  docker compose exec -T api python - cards [label] < scripts/glasses_sim_run.py
  docker compose exec -T api python - items [label] < scripts/glasses_sim_run.py   # uses eBay Browse (~5 calls/item)

cards: right = the exact printing (real photos: any accepted id); name = right Pokémon; wrong_confident = a wrong
printing at >= 0.7 (what the glasses would state as fact). items: brand_ok / model_ok as in scripts/items_eval.py.
"""
import asyncio
import json
import re
import sys
import time
from pathlib import Path

from app.services import catalog, items, matcher, pipeline, vision

ROOT = Path("/data/glasses_eval")


async def card(path: Path, glasses: bool = True) -> dict:
    raw = path.read_bytes()
    t0 = time.perf_counter()
    hires = pipeline.prepare_image(raw, max_side=4032)
    image = pipeline.prepare_image(raw)
    if not glasses and len(hires) == len(image):
        hires = None  # a phone/listing photo no bigger than the read size: the normal path
    read = await vision.read_local(image, hires=hires, locate_first=glasses)
    crop = read.pop("_crop", None)
    ranked, query, conf = await pipeline.identify(read, None, [], crop, image)
    top = ranked[0] if ranked else {}
    return {"pick": top.get("catalog_id"), "name": top.get("name") or read.get("name"), "conf": conf,
            "read": {k: read.get(k) for k in ("name", "number", "hp", "attacks", "crop_method")},
            "sim": (query.get("image_match") or {}).get("top_sim"), "fit": (query.get("text_match") or {}).get("fit"),
            "secs": round(time.perf_counter() - t0, 1)}


async def cards(label: str) -> None:
    rows = []
    sets = [("sim", t["file"], [t["id"]]) for t in json.loads((ROOT / "sim/truth.json").read_text())["cards"]]
    sets += [("real", t["file"], t["accept"]) for t in json.loads((ROOT / "real/truth.json").read_text())["cards"]]
    for kind, f, accept in sets:
        try:
            r = await card(ROOT / kind / f)
        except Exception as e:
            r = {"pick": None, "name": None, "conf": 0, "error": repr(e)[:160]}
        truth_name = (await catalog.get_card(accept[0]) or {}).get("name", "")
        r.update(kind=kind, file=f, accept=accept, right=r["pick"] in accept,
                 name_ok=bool(r.get("name")) and matcher._norm(r["name"]) == matcher._norm(truth_name))
        r["wrong_confident"] = (not r["right"]) and (r.get("conf") or 0) >= 0.7
        rows.append(r)
        print(f"{kind:4} {'OK ' if r['right'] else ('N  ' if r['name_ok'] else 'XX ')}{f[-24:]:24} -> {r.get('pick')} "
              f"conf {r.get('conf')} sim {r.get('sim')} {r.get('read')} {r.get('secs')}s", flush=True)
    summary = {}
    for kind in ("sim", "real"):
        k = [r for r in rows if r["kind"] == kind]
        secs = sorted(r.get("secs") or 0 for r in k)
        summary[kind] = {"n": len(k), "right": sum(r["right"] for r in k), "name_ok": sum(r["name_ok"] for r in k),
                         "wrong_confident": sum(r["wrong_confident"] for r in k), "p50_s": secs[len(secs) // 2] if secs else None}
    print(json.dumps({"label": label, **summary}))
    out = Path("/data/glasses_eval/results")
    out.mkdir(exist_ok=True)
    (out / f"cards_{label}.json").write_text(json.dumps({"summary": summary, "rows": rows}, indent=1))


async def leotri(label: str) -> None:
    """Real seller photos (LeoTri/pokemon-card-photos, eval-ebay): English single cards, raw and graded."""
    rows = [json.loads(l) for l in open(ROOT / "leotri/eval-ebay/metadata.jsonl")]
    rows = [r for r in rows if r["language"] == "en" and r["card_id"] and not r["lot"]]
    out = []
    for r in rows:
        try:
            got = await card(ROOT / "leotri/eval-ebay" / r["file_name"], glasses=False)
        except Exception as e:
            got = {"pick": None, "name": None, "conf": 0, "error": repr(e)[:160]}
        truth_name = (await catalog.get_card(r["card_id"]) or {}).get("name", "")
        got.update(file=r["file_name"], accept=[r["card_id"]], graded=r["graded"], right=got["pick"] == r["card_id"],
                   name_ok=bool(got.get("name")) and matcher._norm(got["name"]) == matcher._norm(truth_name))
        got["wrong_confident"] = (not got["right"]) and (got.get("conf") or 0) >= 0.7
        out.append(got)
        print(f"{'OK ' if got['right'] else ('N  ' if got['name_ok'] else 'XX ')}{'slab ' if r['graded'] else 'raw  '}{r['card_id']:14} -> "
              f"{got.get('pick')} conf {got.get('conf')} sim {got.get('sim')} {got.get('secs')}s", flush=True)
    summary = {}
    for kind, k in (("all", out), ("raw", [x for x in out if not x["graded"]]), ("slab", [x for x in out if x["graded"]])):
        summary[kind] = {"n": len(k), "right": sum(x["right"] for x in k), "name_ok": sum(x["name_ok"] for x in k),
                         "confident": sum((x.get("conf") or 0) >= 0.7 for x in k),
                         "wrong_confident": sum(x["wrong_confident"] for x in k)}
    print(json.dumps({"label": label, **summary}))
    res = Path("/data/glasses_eval/results")
    res.mkdir(exist_ok=True)
    (res / f"leotri_{label}.json").write_text(json.dumps({"summary": summary, "rows": out}, indent=1))


async def sop(label: str) -> None:
    """Deals consistency on real eBay seller photos (Stanford Online Products): two photos of the SAME listing should
    give the same kind of item, category and price. consistent = same eBay category and medians within 35%."""
    import re as _re
    pairs = json.loads((ROOT / "sop/pairs.json").read_text())
    out = []
    for pr in pairs:
        rs = []
        for f in pr["files"]:
            try:
                r = await items.scan_item(pipeline.prepare_image((ROOT / "sop" / f).read_bytes()), use_claude=False)
                rs.append({"q": r["item"].get("search_query"), "what": r["item"].get("what"),
                           "cat": (r["comps"].get("category") or {}).get("name"), "median": (r["comps"].get("stats") or {}).get("median")})
            except Exception as e:
                rs.append({"error": repr(e)[:120]})
        a, b = rs
        words = lambda x: set(_re.findall(r"[a-z]{3,}", (x.get("q") or "").lower()))
        jac = len(words(a) & words(b)) / max(1, len(words(a) | words(b)))
        ma, mb = a.get("median"), b.get("median")
        price_ok = bool(ma and mb and max(ma, mb) / min(ma, mb) <= 1.35)
        same_cat = bool(a.get("cat") and a.get("cat") == b.get("cat"))
        out.append({"product": pr["product"], "a": a, "b": b, "jaccard": round(jac, 2), "same_category": same_cat,
                    "price_ok": price_ok, "consistent": same_cat and price_ok})
        print(f"{'OK ' if out[-1]['consistent'] else 'XX '}{a.get('q')!r:45} | {b.get('q')!r:45} | {a.get('cat')} / {b.get('cat')} | {ma} / {mb}", flush=True)
    summary = {"pairs": len(out), "consistent": sum(x["consistent"] for x in out), "same_category": sum(x["same_category"] for x in out),
               "price_ok": sum(x["price_ok"] for x in out), "mean_jaccard": round(sum(x["jaccard"] for x in out) / max(1, len(out)), 2)}
    print(json.dumps({"label": label, **summary}))
    res = Path("/data/glasses_eval/results")
    res.mkdir(exist_ok=True)
    (res / f"sop_{label}.json").write_text(json.dumps({"summary": summary, "rows": out}, indent=1))


async def item_set(label: str, which: str = "items") -> None:
    rows = []
    for t in json.loads((ROOT / "sim/truth.json").read_text())[which]:
        raw = (ROOT / "sim" / t["file"]).read_bytes()
        t0 = time.perf_counter()
        try:
            r = await items.scan_item(pipeline.prepare_image(raw), buy_price=8, use_claude=False)
            it = r["item"]
        except Exception as e:
            rows.append({"file": t["file"], "brand_ok": False, "model_ok": False, "error": repr(e)[:160]})
            continue
        ok = (it.get("brand") or "").lower().replace("'", "")[:4] == t["brand"].lower().replace("'", "")[:4]
        said = " ".join(x for x in (it.get("what"), it.get("model"), it.get("search_query")) if x).lower()
        m_ok = bool(re.search(t["model_re"], said))
        rows.append({"file": t["file"], "brand": t["brand"], "brand_ok": ok, "model_ok": m_ok, "query": it.get("search_query"),
                     "median": (r["comps"].get("stats") or {}).get("median"), "secs": round(time.perf_counter() - t0, 1)})
        print(f"{'OK ' if ok else 'XX '}{'M ' if m_ok else '- '}{t['brand']:11} {it.get('search_query')!r} "
              f"median {rows[-1]['median']} {rows[-1]['secs']}s", flush=True)
    secs = sorted(r.get("secs") or 0 for r in rows)
    summary = {"n": len(rows), "brand_ok": sum(r["brand_ok"] for r in rows), "model_ok": sum(r["model_ok"] for r in rows),
               "p50_s": secs[len(secs) // 2]}
    print(json.dumps({"label": label, **summary}))
    out = Path("/data/glasses_eval/results")
    out.mkdir(exist_ok=True)
    (out / f"{which}_{label}.json").write_text(json.dumps({"summary": summary, "rows": rows}, indent=1))


if __name__ == "__main__":
    what, label = sys.argv[1], (sys.argv[2] if len(sys.argv) > 2 else "run")
    asyncio.run(cards(label) if what == "cards" else leotri(label) if what == "leotri" else sop(label) if what == "sop"
                else item_set(label, "items_hard" if what == "items_hard" else "items"))

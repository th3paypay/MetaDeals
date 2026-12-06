"""A/B eval of the local card model: per-field read accuracy, JSON validity, latency and final printing, on real photos.

Runs INSIDE the api container against whatever model LOCAL_VLM_URL / LOCAL_VLM_MODEL / LOCAL_VLM_REASONING_EFFORT
point at, through the app's own card path (vision.read_local + pipeline.identify; no Claude, no eBay):
  docker compose exec -T api python - run qwen3vl 8 < scripts/card_ab_eval.py         # label, parallel requests
  docker compose exec -T api python - run qwen3vl-solo 1 20 < scripts/card_ab_eval.py  # single-stream latency, 20 cards
  docker compose exec -T api python - run q4-glasses 8 0 glasses < scripts/card_ab_eval.py  # one set only
  python3 scripts/card_ab_eval.py report qwen3vl qwen4-high                            # on the host: markdown table

Sets (copied to /data/glasses_eval as for scripts/glasses_sim_run.py):
  seller  - real eBay listing photos (LeoTri/pokemon-card-photos eval-ebay), English singles, raw and graded slabs
  glasses - real Meta Ray-Ban Display stills (dim rooms, toploaders, too close) + scans degraded into glasses frames
            (angle, glare, blur, JPEG)
Truth comes from the catalog record of the card id. A field is right if it matches any accepted printing.
Condition is not scored: none of these photos has a known condition grade.
"""
import asyncio
import contextvars
import json
import re
import sys
import time
from pathlib import Path

ROOT = Path("/data/glasses_eval")
OUT = ROOT / "results"
FIELDS = ("name", "number", "set_total", "set_name", "hp")


def _num(s) -> str:
    s = str(s or "").strip().upper().split("/")[0]
    return s.lstrip("0") or ("0" if s else "")


def cases() -> list[dict]:
    rows = [json.loads(l) for l in open(ROOT / "leotri/eval-ebay/metadata.jsonl")]
    out = [{"set": "seller", "path": ROOT / "leotri/eval-ebay" / r["file_name"], "accept": [r["card_id"]],
            "glasses": False, "slab": r["graded"]}
           for r in rows if r["language"] == "en" and r["card_id"] and not r["lot"]]
    out += [{"set": "glasses", "path": ROOT / "real" / t["file"], "accept": t["accept"], "glasses": True, "slab": False}
            for t in json.loads((ROOT / "real/truth.json").read_text())["cards"]]
    out += [{"set": "glasses", "path": ROOT / "sim" / t["file"], "accept": [t["id"]], "glasses": True, "slab": False}
            for t in json.loads((ROOT / "sim/truth.json").read_text())["cards"]]
    return out


async def run(label: str, parallel: int, limit: int | None, only: str | None = None) -> None:
    from app.config import get_settings
    from app.services import catalog, local_llm, matcher, pipeline, vision

    s = get_settings()
    stats: contextvars.ContextVar[dict] = contextvars.ContextVar("stats")
    orig_chat, orig_vj = local_llm.chat, local_llm.vision_json

    async def chat(*a, **k):  # every model call of a card: count it and its tokens (reasoning included)
        t0 = time.perf_counter()
        msg, usage = await orig_chat(*a, **k)
        st = stats.get()
        st["calls"] += 1
        st["completion_tokens"] += usage.get("completion_tokens") or 0
        st["model_s"] += time.perf_counter() - t0
        return msg, usage

    async def vision_json(*a, **k):  # the structured card read: did it come back as valid JSON?
        st = stats.get()
        try:
            out = await orig_vj(*a, **k)
            st["json_ok"] += 1
            return out
        except (ValueError, KeyError) as e:
            st["json_bad"] += 1
            raise RuntimeError(f"invalid JSON: {e!r}"[:160])

    local_llm.chat, local_llm.vision_json = chat, vision_json

    todo = [c for c in cases() if not only or c["set"] == only]
    todo = todo[:limit] if limit else todo
    truth = {}
    for c in todo:
        for cid in c["accept"]:
            if cid not in truth:
                truth[cid] = await catalog.get_card(cid) or {}
    sem = asyncio.Semaphore(parallel)
    rows: list[dict] = []

    async def one(c: dict) -> None:
        async with sem:
            st = {"calls": 0, "completion_tokens": 0, "model_s": 0.0, "json_ok": 0, "json_bad": 0}
            stats.set(st)
            raw = c["path"].read_bytes()
            t0 = time.perf_counter()
            row = {"set": c["set"], "file": c["path"].name, "accept": c["accept"], "slab": c["slab"]}
            try:
                hires = pipeline.prepare_image(raw, max_side=4032)
                image = pipeline.prepare_image(raw)
                if not c["glasses"] and len(hires) == len(image):
                    hires = None
                read = await vision.read_local(image, hires=hires, locate_first=c["glasses"])
                row["read_s"] = round(time.perf_counter() - t0, 2)
                crop = read.pop("_crop", None)
                ranked, _, conf = await pipeline.identify(read, None, [], crop, image)
                row.update(pick=(ranked[0] if ranked else {}).get("catalog_id"), conf=conf,
                           read={k: read.get(k) for k in ("name", "number", "set_total", "set_name_guess", "hp")})
            except Exception as e:
                row.update(pick=None, conf=0, read={}, error=repr(e)[:200])
            row["total_s"] = round(time.perf_counter() - t0, 2)
            row.update({k: (round(v, 2) if isinstance(v, float) else v) for k, v in st.items()})
            rd, cards = row["read"], [truth[i] for i in c["accept"]]
            got = {"name": matcher._norm(rd.get("name") or ""), "number": _num(rd.get("number")),
                   "set_total": _num(rd.get("set_total")), "set_name": matcher._norm(rd.get("set_name_guess") or ""),
                   "hp": str(rd.get("hp") or "").strip()}
            want = [{"name": matcher._norm(t.get("name") or ""), "number": _num(t.get("localId")),
                     "set_total": _num(((t.get("set") or {}).get("cardCount") or {}).get("official")),
                     "set_name": matcher._norm((t.get("set") or {}).get("name") or ""), "hp": str(t.get("hp") or "")}
                    for t in cards]
            row["ok"] = {f: bool(got[f]) and any(got[f] == w[f] for w in want) for f in FIELDS}
            row["ok"]["printing"] = row["pick"] in c["accept"]
            row["wrong_confident"] = (not row["ok"]["printing"]) and (row["conf"] or 0) >= 0.7
            rows.append(row)
            print(f"{len(rows):3}/{len(todo)} {'OK' if row['ok']['printing'] else 'XX'} {c['set']:7} {row['file'][:14]} "
                  f"{rd.get('name')!r:24} {rd.get('number')!r:8} -> {row['pick']} {row['total_s']}s "
                  f"{row['completion_tokens']} tok {row.get('error', '')}", flush=True)

    t0 = time.perf_counter()
    await asyncio.gather(*(one(c) for c in todo))
    meta = {"label": label, "model": s.local_vlm_model, "url": s.local_vlm_url,
            "reasoning_effort": local_llm.reasoning_effort() or None, "parallel": parallel,
            "wall_s": round(time.perf_counter() - t0, 1), "n": len(rows)}
    OUT.mkdir(exist_ok=True)
    (OUT / f"cardab_{label}.json").write_text(json.dumps({"meta": meta, "rows": rows}, indent=1))
    print(json.dumps({**meta, **summarize(rows)["all"]}))


def summarize(rows: list[dict]) -> dict:
    def pct(xs, q):
        xs = sorted(xs)
        return round(xs[min(len(xs) - 1, int(q * len(xs)))], 1) if xs else None

    out = {}
    for name, k in (("all", rows), ("seller", [r for r in rows if r["set"] == "seller"]),
                    ("glasses", [r for r in rows if r["set"] == "glasses"])):
        n = len(k)
        calls = sum(r["json_ok"] + r["json_bad"] for r in k)
        out[name] = {"n": n, **{f: sum(r["ok"][f] for r in k) for f in (*FIELDS, "printing")},
                     "wrong_confident": sum(r["wrong_confident"] for r in k),
                     "json_valid": f"{sum(r['json_ok'] for r in k)}/{calls}", "errors": sum(1 for r in k if r.get("error")),
                     "read_p50_s": pct([r.get("read_s") or r["total_s"] for r in k], 0.5),
                     "read_p95_s": pct([r.get("read_s") or r["total_s"] for r in k], 0.95),
                     "total_p50_s": pct([r["total_s"] for r in k], 0.5), "total_p95_s": pct([r["total_s"] for r in k], 0.95),
                     "tokens_p50": pct([r["completion_tokens"] for r in k], 0.5)}
    return out


def report(labels: list[str]) -> None:
    """Markdown table from results copied to eval/results/cardab_<label>.json."""
    res = Path(__file__).resolve().parent.parent / "eval/results"
    data = [json.loads((res / f"cardab_{l}.json").read_text()) for l in labels]
    sums = [summarize(d["rows"]) for d in data]
    print("| | " + " | ".join(f"{d['meta']['label']} ({d['meta']['model']}, effort {d['meta']['reasoning_effort'] or '-'}, "
                                f"{d['meta']['parallel']} parallel)" for d in data) + " |")
    print("|---|" + "---|" * len(data))
    for part in ("all", "seller", "glasses"):
        n = sums[0][part]["n"]
        for f in (*FIELDS, "printing"):
            print(f"| {part} {f} (of {n}) | " + " | ".join(f"{s[part][f]} ({100 * s[part][f] / max(1, n):.0f}%)" for s in sums) + " |")
        for f in ("wrong_confident", "json_valid", "errors", "read_p50_s", "read_p95_s", "total_p50_s", "total_p95_s", "tokens_p50"):
            print(f"| {part} {f} | " + " | ".join(str(s[part][f]) for s in sums) + " |")
    print("| wall time (s) | " + " | ".join(str(d["meta"]["wall_s"]) for d in data) + " |")


if __name__ == "__main__":
    cmd = sys.argv[1]
    if cmd == "run":
        asyncio.run(run(sys.argv[2], int(sys.argv[3]) if len(sys.argv) > 3 else 8,
                        int(sys.argv[4] or 0) or None if len(sys.argv) > 4 else None, sys.argv[5] if len(sys.argv) > 5 else None))
    elif cmd == "report":
        report(sys.argv[2:])

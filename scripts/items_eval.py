#!/usr/bin/env python3
"""Real product photos (eval/items) through /api/v1/items/scan.

brand_ok: the brand; model_ok: the exact model/pattern (truth model_re against what/model/search_query), the stricter
measure of whether the right product gets priced. --no-claude measures the Spark-only path.
Usage: items_eval.py --token T [--base URL] [--no-claude]"""
import argparse, json, re, subprocess, time
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
ap = argparse.ArgumentParser(); ap.add_argument("--token", required=True); ap.add_argument("--base", default="http://127.0.0.1:8088")
ap.add_argument("--no-claude", action="store_true")
a = ap.parse_args()
truth = json.loads((ROOT / "eval/items/truth.json").read_text())
rows = []
for t in truth:
    t0 = time.time()
    out = subprocess.run(["curl", "-s", "-H", f"Authorization: Bearer {a.token}", "-F", f"image=@{ROOT}/eval/items/{t['file']}",
                          "-F", "buy_price=8", "-F", f"claude={'false' if a.no_claude else 'true'}", a.base + "/api/v1/items/scan"], capture_output=True, text=True).stdout
    try:
        r = json.loads(out); it, c, d = r["item"], r["comps"], r["deal"]
    except Exception:
        rows.append({"file": t["file"], "brand_ok": False, "error": out[:200]}); continue
    ok = (it.get("brand") or "").lower().replace("'", "")[:4] == t["brand"].lower().replace("'", "")[:4]
    said = " ".join(x for x in (it.get("what"), it.get("model"), it.get("search_query")) if x).lower()
    model_ok = bool(re.search(t["model_re"], said))
    rows.append({"file": t["file"], "brand": t["brand"], "brand_ok": ok, "model_ok": model_ok, "query": it.get("search_query"),
                 "claude": any("claude" in x for x in r["route"]), "total_ms": r.get("timings_ms", {}).get("total"), "median": c["stats"].get("n") and c["stats"].get("median"),
                 "n": c["stats"].get("n"), "category": (c.get("category") or {}).get("name"), "verdict": d["verdict"],
                 "route": r["route"], "secs": round(time.time() - t0, 1)})
    print(f"{'OK ' if ok else 'XX '}{'M ' if model_ok else '- '}{t['brand']:11} median {rows[-1]['median']} n {rows[-1]['n']} "
          f"{d['verdict']} {rows[-1]['secs']}s {'claude ' if rows[-1]['claude'] else ''}| {it.get('search_query')}")
summary = {"brand_ok": sum(r["brand_ok"] for r in rows), "model_ok": sum(r.get("model_ok", False) for r in rows),
           "claude": sum(r.get("claude", False) for r in rows), "n": len(rows),
           "p50_s": sorted(r.get("secs", 99) for r in rows)[len(rows) // 2]}
(ROOT / "eval/results/items.json").write_text(json.dumps({"summary": summary, "rows": rows}, indent=1))
print(summary)

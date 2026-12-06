#!/usr/bin/env python3
"""Real-shelf eval for the aisle scan: 8 real shelves (4 Ray-Ban Display thrift stills, 4 retail phone photos) with
hand-labelled products and price tags (eval/shelves_real/truth.json), scored through /api/v1/items/aisle.

  python3 scripts/shelf_eval.py run --token T --label L [--only glasses|phone] [--base URL]   # ~25 eBay calls/shelf
  python3 scripts/shelf_eval.py run --token T --label L --file glasses_funko_wall.jpg       # one shelf
  python3 scripts/shelf_eval.py score --label L                                             # re-score saved replies

Scores: found = labelled products some scanned item names; tags right/wrong = the price given to that product vs its
shelf label (a tag on an item whose label is not in the photo counts wrong); false_deals = BUY/MAYBE on new retail
stock at full price, where no real flip exists.
"""
import argparse, json, re, subprocess, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SET = ROOT / "eval" / "shelves_real"
RES = ROOT / "eval" / "results"


def text_of(f: dict) -> str:
    it, c = f["item"], f.get("comps") or {}
    return " ".join(str(x) for x in (it.get("brand"), it.get("model"), it.get("what"), it.get("search_query"), c.get("query")) if x)


def score_shelf(shelf: dict, reply: dict) -> dict:
    found_items = reply.get("items") or []
    used, rows = set(), []
    for p in shelf["products"]:
        rx = re.compile(p["name"], re.I)
        hit = next((i for i, f in enumerate(found_items) if i not in used and rx.search(text_of(f))), None)
        if hit is None:
            hit = next((i for i, f in enumerate(found_items) if rx.search(text_of(f))), None)  # duplicates on a shelf
        row = {"product": p["name"], "found": hit is not None}
        if hit is not None:
            used.add(hit)
            tag = found_items[hit]["item"].get("price_tag_usd")
            row["tag"] = tag
            if "tag" in p:
                want = p["tag"] if isinstance(p["tag"], list) else [p["tag"]]
                row["tag_right"] = tag is not None and any(w is not None and abs(tag - w) < 0.02 for w in want)
                row["tag_wrong"] = tag is not None and not row["tag_right"]
        rows.append(row)
    deals = [f for f in found_items if f["deal"].get("verdict") in ("BUY", "MAYBE")]
    return {"file": shelf["file"], "source": shelf["source"], "items": len(found_items),
            "found": sum(r["found"] for r in rows), "products": len(rows),
            "tags_labelled": sum(1 for p in shelf["products"] if "tag" in p),
            "tags_right": sum(r.get("tag_right", False) for r in rows), "tags_wrong": sum(r.get("tag_wrong", False) for r in rows),
            "false_deals": 0 if shelf["deals_possible"] else len(deals),
            "deals": [f"{f['deal']['verdict']} {text_of(f)[:50]} tag {f['item'].get('price_tag_usd')} resale {f['deal'].get('est_resale')}"
                      for f in deals],
            "secs": (reply.get("timings_ms") or {}).get("total", 0) / 1000, "rows": rows}


def summarize(scored: list[dict]) -> dict:
    out = {}
    for part in ("all", "glasses", "phone"):
        k = [s for s in scored if part == "all" or s["source"] == part]
        out[part] = {key: round(sum(s[key] for s in k), 1) for key in
                     ("items", "found", "products", "tags_labelled", "tags_right", "tags_wrong", "false_deals", "secs")}
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["run", "score"])
    ap.add_argument("--token", default="")
    ap.add_argument("--label", required=True)
    ap.add_argument("--only", choices=["glasses", "phone"])
    ap.add_argument("--file", help="one shelf, e.g. glasses_funko_wall.jpg")
    ap.add_argument("--base", default="http://127.0.0.1:8088")
    a = ap.parse_args()
    truth = json.loads((SET / "truth.json").read_text())["shelves"]
    raw_path = RES / f"shelves_real_{a.label}_raw.json"
    raw = json.loads(raw_path.read_text()) if raw_path.exists() else {}
    if a.cmd == "run":
        for s in truth:
            if (a.only and s["source"] != a.only) or (a.file and s["file"] != a.file):
                continue
            t0 = time.time()
            out = subprocess.run(["curl", "-s", "-m", "1800", "-H", f"Authorization: Bearer {a.token}", "-F", f"image=@{SET / s['file']}",
                                  "-F", "source=eval", f"{a.base}/api/v1/items/aisle"], capture_output=True, text=True).stdout
            try:
                reply = json.loads(out)
            except ValueError:
                reply = {"items": [], "error": out[:200]}
            # keep what scoring needs (no crops or display pages)
            raw[s["file"]] = {"timings_ms": reply.get("timings_ms"), "error": reply.get("error") or reply.get("detail"),
                              "items": [{k: f.get(k) for k in ("where", "box", "item", "comps", "deal")} for f in reply.get("items") or []]}
            for f in raw[s["file"]]["items"]:
                f["comps"] = {k: (f["comps"] or {}).get(k) for k in ("query", "stats", "category")}
            print(f"{s['file']}: {len(raw[s['file']]['items'])} items in {time.time() - t0:.0f}s", flush=True)
            raw_path.write_text(json.dumps(raw, indent=1))
    scored = [score_shelf(s, raw[s["file"]]) for s in truth if s["file"] in raw]
    for s in scored:
        print(f"{s['file']:26} items {s['items']:2}  found {s['found']:2}/{s['products']:2}  tags {s['tags_right']} right "
              f"{s['tags_wrong']} wrong of {s['tags_labelled']}  false deals {s['false_deals']}  {s['secs']:.0f}s")
        for d in s["deals"]:
            print("    " + d)
    summary = summarize(scored)
    print(json.dumps(summary))
    (RES / f"shelves_real_{a.label}.json").write_text(json.dumps({"summary": summary, "shelves": scored}, indent=1))


if __name__ == "__main__":
    main()

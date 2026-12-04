#!/usr/bin/env python3
"""Real multi-card photos through /api/v1/scans/multi (ebay=false: identification only, no eBay quota, no Claude).

  tcgar      - TCG-AR real set (Cioppa et al. 2026): 51 top-down table scenes, 636 cards with pokemontcg.io ids
  classified - LeoTri/pokemon-card-photos classifieds: 153 real marketplace photos with 2+ identified cards (530)
Data: eval/datasets/ (downloaded Dec 3 with Alex's OK; not in git). Score per photo: right = cards whose exact
printing is among the scan's answers (multiset); wrong_confident = answers at >= 0.8 that aren't in the photo.
Usage: real_multi_eval.py --token T [--base URL] [--only tcgar|classified] [--limit N]
"""
import argparse, json, re, time, urllib.request, uuid
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DS = ROOT / "eval/datasets"


def tcgdex_id(ptcg: str) -> str:
    """pokemontcg.io -> TCGdex: sv4pt5-54 -> sv04.5-54, sv1-166 -> sv01-166, swsh12pt5-1 -> swsh12.5-1."""
    s, n = ptcg.rsplit("-", 1)
    m = re.fullmatch(r"sv(\d+)(pt5)?", s)
    if m:
        s = f"sv{int(m.group(1)):02d}" + (".5" if m.group(2) else "")
    else:
        s = s.replace("pt5", ".5")
    return f"{s}-{n}"


def canon(cid: str) -> str:
    """Compare ids across sources: me1-114 = me01-114, neo1-057 = neo1-57, sv4.5 = sv04.5."""
    s, n = cid.rsplit("-", 1)
    m = re.fullmatch(r"(sv|me)(\d+)(\.5)?", s)
    if m:
        s = f"{m.group(1)}{int(m.group(2)):02d}{m.group(3) or ''}"
    return f"{s.lower()}-{n.lstrip('0').upper() or '0'}"


def scenes(only: str | None):
    out = []
    if only in (None, "tcgar"):
        ann = DS / "tcgar/repo/assets/AI database/real/annotations_identity"
        for f in sorted(ann.glob("*.txt"), key=lambda p: int(p.stem)):
            lines = [x for x in (l.split() for l in f.read_text().splitlines()) if len(x) > 8]
            ids = [tcgdex_id(x[8]) for x in lines if x[8] != "unknown"]
            img = DS / "tcgar/images/real/images" / f"{f.stem}.png"
            if ids and img.exists():
                out.append({"set": "tcgar", "file": str(img), "ids": ids, "complete": len(ids) == len(lines)})
    if only in (None, "classified"):
        for r in map(json.loads, (DS / "leotri/data/classifieds/metadata.jsonl").read_text().splitlines()):
            ids = [c["card_id"] for c in r.get("cards") or [] if c.get("card_id")]
            if r.get("labelled") and len(ids) >= 2:
                complete = all(c.get("card_id") for c in r["cards"]) and not r.get("missed_cards")
                out.append({"set": "classified", "file": str(DS / "leotri/data/classifieds" / r["file_name"]), "ids": ids,
                            "complete": complete})
    return out


def scan(base, token, path):
    b = Path(path).read_bytes()
    bd = uuid.uuid4().hex
    body = (f"--{bd}\r\nContent-Disposition: form-data; name=\"ebay\"\r\n\r\nfalse\r\n"
            f"--{bd}\r\nContent-Disposition: form-data; name=\"source\"\r\n\r\neval\r\n"
            f"--{bd}\r\nContent-Disposition: form-data; name=\"image\"; filename=\"x.jpg\"\r\nContent-Type: image/jpeg\r\n\r\n").encode() + b + f"\r\n--{bd}--\r\n".encode()
    req = urllib.request.Request(base + "/api/v1/scans/multi", data=body,
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": f"multipart/form-data; boundary={bd}"})
    return json.loads(urllib.request.urlopen(req, timeout=900).read())


INDEX: set[str] = set()


def main():
    global INDEX
    p = ROOT / "eval/results/index_ids.txt"  # the catalog index's ids (written by the gate/runner from the api container)
    if p.exists():
        INDEX = {canon(x) for x in p.read_text().split()}
    ap = argparse.ArgumentParser(); ap.add_argument("--token", required=True); ap.add_argument("--base", default="http://127.0.0.1:8088")
    ap.add_argument("--only"); ap.add_argument("--limit", type=int); ap.add_argument("--label", default="run")
    a = ap.parse_args()
    rows = []
    for s in scenes(a.only)[: a.limit]:
        t0 = time.time()
        try:
            r = scan(a.base, a.token, s["file"])
        except Exception as e:
            rows.append({**s, "error": repr(e)[:200], "right": 0, "found": 0, "wrong_confident": []}); continue
        truth = [canon(i) for i in s["ids"]]
        known = [t for t in truth if t in INDEX] if INDEX else truth  # cards our English catalog can't know don't count
        got = [canon(c["card"]["catalog_id"]) for c in r["cards"] if c.get("card")]
        sure = [canon(c["card"]["catalog_id"]) for c in r["cards"] if c.get("card") and c["confidence"] >= 0.8]
        right = sum((Counter(got) & Counter(known)).values())
        rows.append({"set": s["set"], "file": Path(s["file"]).name, "n": len(known), "n_all": len(truth), "found": len(r["cards"]),
                     "right": right, "wrong_confident": [g for g in sure if g not in truth],
                     "complete": bool(s.get("complete")) and len(known) == len(truth), "secs": round(time.time() - t0, 1)})
        print(f"{s['set']:10} {Path(s['file']).name[:28]:28} cards {len(s['ids']):2} found {len(r['cards']):2} right {right:2} "
              f"wrong-confident {rows[-1]['wrong_confident']} {rows[-1]['secs']}s", flush=True)
    summary = {}
    for k in sorted({r["set"] for r in rows}):
        rs = [r for r in rows if r["set"] == k]
        summary[k] = {"photos": len(rs), "cards": sum(r.get("n", 0) for r in rs), "cards_incl_unknown": sum(r.get("n_all", 0) for r in rs),
                      "found": sum(r["found"] for r in rs),
                      "right": sum(r["right"] for r in rs), "wrong_confident": sum(len(r["wrong_confident"]) for r in rs),
                      # only photos where every card is labelled and catalogued can prove an answer wrong
                      "wrong_confident_verified": sum(len(r["wrong_confident"]) for r in rs if r.get("complete"))}
    print(json.dumps({"label": a.label, **summary}))
    (ROOT / "eval/results").mkdir(exist_ok=True)
    (ROOT / f"eval/results/real_multi_{a.label}.json").write_text(json.dumps({"summary": summary, "rows": rows}, indent=1))


if __name__ == "__main__":
    main()

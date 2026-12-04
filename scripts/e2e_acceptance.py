#!/usr/bin/env python3
"""Phase D acceptance test against the RUNNING stack (real APIs, real database).

Usage:  CARDSCOUT_TOKEN=cs_... python3 scripts/e2e_acceptance.py [--base http://127.0.0.1:8088] [--image card.jpg]
Writes a JSON + Markdown report to reports/.
Steps that need Claude are reported as SKIPPED (not passed) when ANTHROPIC_API_KEY is not configured.
"""

import argparse
import json
import os
import sys
import time
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def req(base, path, token, method="GET", body=None, files=None, data=None, timeout=180):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    payload = None
    if files or data:
        boundary = uuid.uuid4().hex
        parts = []
        for k, v in (data or {}).items():
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
        for k, (fname, content, ctype) in (files or {}).items():
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"; filename="{fname}"\r\n'
                         f"Content-Type: {ctype}\r\n\r\n".encode() + content + b"\r\n")
        parts.append(f"--{boundary}--\r\n".encode())
        payload = b"".join(parts)
        headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
    elif body is not None:
        payload = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    r = urllib.request.Request(base + path, data=payload, headers=headers, method=method)
    with urllib.request.urlopen(r, timeout=timeout) as resp:
        ctype = resp.headers.get("content-type", "")
        raw = resp.read()
        return resp.status, (json.loads(raw) if "json" in ctype else raw)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8088")
    ap.add_argument("--image", help="photo of a real card; default: the official TCGdex scan of Base Set Charizard")
    ap.add_argument("--hint", default="Charizard 4/102")
    ap.add_argument("--asking", default="650")
    args = ap.parse_args()
    token = os.environ.get("CARDSCOUT_TOKEN")
    if not token:
        print("set CARDSCOUT_TOKEN (create one in Admin -> Devices or `docker compose exec api python -m app.cli create-token e2e`)")
        return 2

    results = []

    def step(n, name, fn):
        t0 = time.time()
        try:
            status, detail = fn()
        except Exception as e:  # report, keep going
            status, detail = "FAIL", f"{e.__class__.__name__}: {e}"
        results.append({"step": n, "name": name, "status": status, "detail": detail, "seconds": round(time.time() - t0, 2)})
        print(f"[{status:7}] {n:>2}. {name} — {detail if isinstance(detail, str) else json.dumps(detail)[:160]}")

    ctx: dict = {}

    def s1():
        code, h = req(args.base, "/api/v1/health", None)
        ctx["health"] = h
        code2, page = req(args.base, "/sim/", None)
        ok = code == 200 and code2 == 200 and b"id=\"hud\"" in page  # the simulated glasses display
        return ("PASS" if ok else "FAIL"), f"health={h['status']} claude={h['claude']} simulator page served"

    def s2():
        if args.image:
            img = Path(args.image).read_bytes()
            ctx["image_source"] = args.image
        else:
            img = urllib.request.urlopen("https://assets.tcgdex.net/en/base/base1/4/high.jpg", timeout=30).read()
            ctx["image_source"] = "TCGdex official scan base1-4 (stand-in for a phone photo)"
        ctx["image"] = img
        return "PASS", f"{len(img)} bytes from {ctx['image_source']}"

    def s3():
        code, sess = req(args.base, "/api/v1/sessions", token, "POST", body={"label": "e2e acceptance"})
        ctx["session"] = sess["id"]
        claude_on = ctx["health"]["claude"] == "configured"
        data = {"session_id": sess["id"], "asking_price": args.asking, "source": "e2e"}
        if not claude_on:
            data["hint"] = args.hint  # without Claude, identification needs the typed hint
        code, r = req(args.base, "/api/v1/scans", token, "POST", files={"image": ("card.jpg", ctx["image"], "image/jpeg")}, data=data)
        ctx["scan"] = r
        return ("PASS" if code == 200 and r.get("id") else "FAIL"), f"scan {r.get('id')} status={r.get('status')} in {r.get('timings_ms', {}).get('total')}ms"

    def s4():
        r = ctx["scan"]
        card = r.get("card") or {}
        method = r["identification"]["method"]
        ok = bool(card.get("catalog_id"))
        status = "PASS" if ok else "FAIL"
        if method == "manual_hint":
            status = "PARTIAL" if ok else "FAIL"
        return status, f"{card.get('name')} {card.get('set_name')} #{card.get('number')}/{card.get('set_total')} ({card.get('catalog_id')}) via {method}, conf {r['identification']['confidence']}"

    def s5():
        m = ctx["scan"]["market"]
        real = [p for p in m["sources"] if not p["is_fixture"]]
        ok = m["reference_price_usd"] and real
        return ("PASS" if ok else "FAIL"), f"reference ${m['reference_price_usd']} — {m['reference_basis']}; {len(real)} live price points"

    def s6():
        c = ctx["scan"]["comps"]
        kinds = sorted({i["kind"] for i in c["items"]})
        if any(i["kind"] == "sold" for i in c["items"]):
            return "PASS", f"{len(c['items'])} items {kinds}"
        return ("PARTIAL" if c["items"] else "FAIL"), f"{len(c['items'])} items {kinds}; {c['reason']}"

    def s7():
        cond = ctx["scan"]["condition"]
        if ctx["scan"]["identification"]["method"] == "manual_hint":
            return "SKIPPED", "condition analysis needs Claude vision (ANTHROPIC_API_KEY)"
        return "PASS", f"{cond['grade_estimate']} ({cond['confidence']}) issues={cond['issues'][:3]}"

    def s8():
        o = ctx["scan"]["offer"]
        ok = o and o["opening"] <= o["target"] <= o["maximum"]
        return ("PASS" if ok else "FAIL"), f"open ${o['opening']} / target ${o['target']} / max ${o['maximum']}" if o else "no offer"

    def s9():
        r = ctx["scan"]
        for _ in range(20):  # progressive results: Claude review + summary land a few seconds after the first answer
            if not r.get("pending"):
                break
            time.sleep(1)
            _, r = req(args.base, f"/api/v1/scans/{r['id']}", token)
        ctx["scan"] = r
        rec, ident = r["recommendation"], r["identification"]
        review = ident.get("claude_review")
        route = ident.get("route") or []
        if not any("claude" in x for x in route):
            return "SKIPPED", f"Claude not used for this card (route {route}); verdict {rec['verdict']}: {rec['summary']}"
        detail = f"route {route}; Claude review agrees={review.get('agrees') if review else None}; {rec['verdict']}: {rec['summary']}"
        return ("PASS" if review is None or review.get("agrees") is not None else "FAIL"), detail

    def s10():
        d = ctx["scan"]["display"]
        pages = ctx["scan"]["display_pages"]
        ok = d["layout"] == "scan_result" and d["verdict"] and all(len(p["lines"]) <= 6 for p in pages)
        return ("PASS" if ok else "FAIL"), {"page1": d, "pages": len(pages)}

    def s11():
        sid = ctx["scan"]["id"]
        _, lst = req(args.base, f"/api/v1/scans?session_id={ctx['session']}", token)
        _, again = req(args.base, f"/api/v1/scans/{sid}", token)
        code, img = req(args.base, f"/api/v1/scans/{sid}/image", token)
        _, v = req(args.base, "/api/v1/voice", token, "POST", body={"text": "asking 1", "scan_id": sid})
        ok = lst and lst[0]["id"] == sid and again["id"] == sid and code == 200 and len(img) > 1000 and v["scan"]["asking_price"] == 1
        return ("PASS" if ok else "FAIL"), f"history has scan, reload ok, image {len(img)} bytes, voice re-price -> {v['scan']['recommendation']['verdict']}"

    steps = [
        ("Open the companion app (simulator served, backend healthy)", s1),
        ("Upload or photograph a card", s2),
        ("Send the image to the DGX Spark", s3),
        ("Identify exact card and printing", s4),
        ("Retrieve real market data", s5),
        ("Retrieve comparable sales", s6),
        ("Evaluate visible condition and uncertainty", s7),
        ("Calculate opening, target and maximum offers", s8),
        ("Receive Claude's recommendation", s9),
        ("Render the simulated glasses display", s10),
        ("Save the scan and retrieve it later", s11),
    ]
    for i, (name, fn) in enumerate(steps, 1):
        step(i, name, fn)

    out = ROOT / "reports"
    out.mkdir(exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    (out / f"e2e-{stamp}.json").write_text(json.dumps({"base": args.base, "health": ctx.get("health"), "results": results,
                                                       "scan": ctx.get("scan")}, indent=2, default=str))
    md = [f"# End-to-end acceptance — {stamp}", "", f"Backend: `{args.base}` · Claude: {ctx.get('health', {}).get('claude')}", "",
          "| # | Step | Result | Detail |", "|---|---|---|---|"]
    for r in results:
        d = r["detail"] if isinstance(r["detail"], str) else json.dumps(r["detail"])[:200]
        md.append(f"| {r['step']} | {r['name']} | **{r['status']}** | {d.replace('|', '/')} |")
    (out / f"e2e-{stamp}.md").write_text("\n".join(md) + "\n")
    (out / "e2e-latest.md").write_text("\n".join(md) + "\n")
    fails = [r for r in results if r["status"] == "FAIL"]
    print(f"\n{len(results) - len(fails)}/{len(results)} without failure; report: reports/e2e-{stamp}.md")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""No-regression gate for the improvement loop. Runs every check against the LIVE stack and compares to eval/baseline.json.

  python3 scripts/regression_gate.py            # run everything, exit 0 = pass, 1 = regression
  python3 scripts/regression_gate.py --ratchet  # on pass, raise the baseline to the new results (never lowers it)

Needs CARDSCOUT_TOKEN (a device token) in the environment. Writes eval/gate_latest.json.
"""
import argparse, json, os, re, subprocess, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = os.environ.get("PY", "/tmp/claude-1000/venvcheck/.venv/bin/python")
BASE = ROOT / "eval" / "baseline.json"


def sh(cmd, timeout=1800):
    p = subprocess.run(cmd, shell=True, cwd=ROOT, capture_output=True, text=True, timeout=timeout)
    return p.returncode, p.stdout + p.stderr


def tcgdex_up() -> bool:
    import urllib.request
    try:  # normal certificate verification; an expired cert counts as down
        with urllib.request.urlopen("https://api.tcgdex.net/v2/en/cards/base1-4", timeout=15) as r:
            return r.status == 200
    except Exception:
        return False


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--ratchet", action="store_true"); ap.add_argument("--skip", default="")
    a = ap.parse_args()
    tok = os.environ.get("CARDSCOUT_TOKEN") or sys.exit("set CARDSCOUT_TOKEN")
    skip = set(a.skip.split(",")) if a.skip else set()
    # Rule 8: protect the eBay Browse quota (5,000/day). eBay-heavy checks need >= 2,000 left; below 1,000 don't run at all.
    import urllib.request
    try:
        h = json.loads(urllib.request.urlopen("http://127.0.0.1:8088/api/v1/health", timeout=15).read())
        rem = h.get("ebay_browse_remaining_today")
    except Exception:
        rem = None
    if rem is not None and rem < 1000:
        print(json.dumps({"pass": None, "reason": f"eBay Browse quota reserve: {rem} left today; gate not run"}))
        sys.exit(2)
    if rem is not None and rem < 2000:
        skip |= {"items", "aisle"}  # multi runs with ebay=false (identification only), so it costs no quota
        print(f"eBay Browse quota {rem} < 2000: lean gate (skipping items, aisle)")
    m: dict = {}
    t0 = time.time()
    if "tests" not in skip:
        rc, out = sh("docker compose run --rm -T api pytest -p no:cacheprovider")
        g = re.search(r"(\d+) passed", out); f = re.search(r"(\d+) failed", out)
        m["tests_passed"], m["tests_failed"] = int(g.group(1)) if g else 0, int(f.group(1)) if f else (0 if rc == 0 else 1)
    if "single" not in skip:
        sh(f"{PY} scripts/vlm_eval.py pipeline --token {tok} --label gate")
        d = json.loads((ROOT / "eval/results/pipeline-gate-glasses.json").read_text())
        rows = d["rows"]
        m["single_correct"] = d["summary"]["correct"]
        m["single_wrong_confident"] = sum(1 for r in rows if not r["ok"] and (r["conf"] or 0) >= 0.8)
        m["single_p50_s"] = d["summary"]["p50_s"]
    if "multi" not in skip:
        sh(f"{PY} scripts/multi_eval.py run --token {tok}")
        rows = json.loads((ROOT / "eval/results/multi.json").read_text())
        m["multi_right"] = sum(r["right"] for r in rows)
        m["multi_wrong_confident"] = sum(len(r["wrong_confident"]) for r in rows)
    if "items" not in skip:
        sh(f"{PY} scripts/items_eval.py --token {tok}")
        d = json.loads((ROOT / "eval/results/items.json").read_text())
        m["items_brand_ok"] = d["summary"]["brand_ok"]
        by = {r.get("brand"): r for r in d["rows"]}
        # comps sanity: consoles/radios must not be priced as their accessories (was $30 / $17 before the category fix)
        m["items_comps_sane"] = int(all((by.get(b) or {}).get("median") and by[b]["median"] >= 60 for b in ("Nintendo", "Bose")))
    if "aisle" not in skip:
        sh(f"{PY} scripts/aisle_eval.py run --token {tok}")
        d = json.loads((ROOT / "eval/results/aisle.json").read_text())
        m["aisle_found"], m["aisle_tags_ok"] = d["summary"]["found"], d["summary"]["tags_ok"]
        m["aisle_p50_s"] = d["summary"]["p50_s"]
        m["aisle_invented_prices"] = d["summary"].get("invented", 0)
    if "life" not in skip:  # everyday mode, Spark only: no Claude, no eBay calls
        sh(f"{PY} scripts/life_eval.py --token {tok}")
        d = json.loads((ROOT / "eval/results/life.json").read_text())
        m["life_look_ok"], m["life_tasks_ok"] = d["summary"]["look_ok"], d["summary"]["tasks_ok"]
        m["life_look_p50_s"] = d["summary"]["look_p50_s"]
    if "extras" not in skip:  # live captions, barcodes, listing cutouts (Spark only, no eBay)
        sh(f"{PY} scripts/extras_eval.py --token {tok}")
        d = json.loads((ROOT / "eval/results/extras.json").read_text())["summary"]
        m["captions_word_recall"], m["captions_chunk_p50_s"] = d["captions_word_recall"], d["captions_chunk_p50_s"]
        m["barcode_ok"], m["cutout_ok"] = d["barcode_ok"], d["cutout_ok"]
    if "real" not in skip:  # real photos (Spark only, no Claude/eBay): LeoTri seller photos + the glasses test set
        sh("docker compose exec -T api test -d /data/glasses_eval/leotri || docker compose cp eval/datasets/leotri/data api:/data/glasses_eval/leotri")
        sh("docker compose exec -T api python - leotri gate < scripts/glasses_sim_run.py")
        rc, out = sh("docker compose exec -T api cat /data/glasses_eval/results/leotri_gate.json")
        try:
            d = json.loads(out[out.index("{"):])["summary"]
            m["real_cards_right"], m["real_cards_wrong_confident"] = d["all"]["right"], d["all"]["wrong_confident"]
            m["real_slabs_right"] = d["slab"]["right"]
        except (ValueError, KeyError):
            m["real_cards_right"] = 0  # the run failed: counts as a regression
        sh("docker compose exec -T api python - cards gate < scripts/glasses_sim_run.py")
        rc, out = sh("docker compose exec -T api cat /data/glasses_eval/results/cards_gate.json")
        try:
            d = json.loads(out[out.index("{"):])["summary"]
            m["glasses_name_ok"] = d["sim"]["name_ok"] + d["real"]["name_ok"]
            m["glasses_right"] = d["sim"]["right"] + d["real"]["right"]
            m["glasses_wrong_confident"] = d["sim"]["wrong_confident"] + d["real"]["wrong_confident"]
        except (ValueError, KeyError):
            m["glasses_name_ok"] = 0
    if "e2e" not in skip:
        up = tcgdex_up()
        m["tcgdex_up"] = int(up)
        # Catalog down: Base Set Charizard has no trustworthy offline price (its eBay asks include reprints), so the
        # end-to-end run uses a card whose asks are clean. All 11 steps must still pass.
        e2e_args = "" if up else " --image eval/images/swsh7-215_clean.png --hint 'Umbreon VMAX 215/203' --asking 1500"
        rc, out = sh(f"CARDSCOUT_TOKEN={tok} python3 scripts/e2e_acceptance.py{e2e_args}")
        m["e2e_failures"] = out.count("[FAIL")
        if m["e2e_failures"]:  # one retry: third-party APIs (TCGdex, eBay) have short outages; a real regression fails twice
            time.sleep(30)
            rc, out = sh(f"CARDSCOUT_TOKEN={tok} python3 scripts/e2e_acceptance.py{e2e_args}")
            m["e2e_failures_first_try"] = m["e2e_failures"]
            m["e2e_failures"] = out.count("[FAIL")
    m["gate_minutes"] = round((time.time() - t0) / 60, 1)

    base = json.loads(BASE.read_text()) if BASE.exists() else {}
    higher = ["tests_passed", "single_correct", "multi_right", "items_brand_ok", "items_comps_sane", "aisle_found", "aisle_tags_ok",
              "life_look_ok", "life_tasks_ok", "captions_word_recall", "barcode_ok", "cutout_ok",
              "real_cards_right", "real_slabs_right", "glasses_name_ok", "glasses_right"]
    zero = ["tests_failed", "single_wrong_confident", "multi_wrong_confident", "e2e_failures", "glasses_wrong_confident"]
    problems = []
    noise = {"aisle_found": 2, "aisle_tags_ok": 3, "multi_right": 1, "life_look_ok": 1, "captions_word_recall": 0.07,
             "real_cards_right": 2, "real_slabs_right": 1, "glasses_name_ok": 1, "glasses_right": 1}  # run-to-run noise from batched model calls
    for k in higher:
        if k in m and k in base and m[k] < base[k] - noise.get(k, 0):
            problems.append(f"{k}: {m[k]} < baseline {base[k]} (noise band {noise.get(k, 0)})")
    for k in zero:
        if m.get(k, 0) > 0:
            problems.append(f"{k}: {m[k]} (must be 0)")
    lower = {"aisle_invented_prices": 1, "real_cards_wrong_confident": 0}  # lower is better; value = allowed noise above baseline
    for k, band in lower.items():
        if k in m and k in base and m[k] > base[k] + band:
            problems.append(f"{k}: {m[k]} > baseline {base[k]} (+{band})")
    if "single_p50_s" in m and "single_p50_s" in base and m["single_p50_s"] > base["single_p50_s"] * 1.2:
        problems.append(f"single_p50_s: {m['single_p50_s']} > 1.2 x baseline {base['single_p50_s']}")
    result = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "metrics": m, "baseline": base, "pass": not problems, "problems": problems}
    (ROOT / "eval/gate_latest.json").write_text(json.dumps(result, indent=1))
    with (ROOT / "eval/gate_history.jsonl").open("a") as f:  # one line per run, for the admin dashboard
        f.write(json.dumps({"at": result["at"], "pass": result["pass"], "problems": problems, "metrics": m}) + "\n")
    print(json.dumps(result, indent=1))
    if not problems and a.ratchet:
        new = dict(base)
        for k in higher:
            if k in m and k not in noise:  # noisy metrics are anchored to calibration runs, not ratcheted on a lucky run
                new[k] = max(m[k], base.get(k, m[k]))
        if "single_p50_s" in m:
            new["single_p50_s"] = min(m["single_p50_s"], base.get("single_p50_s", m["single_p50_s"]))
        BASE.write_text(json.dumps(new, indent=1))
    sys.exit(0 if not problems else 1)


main()

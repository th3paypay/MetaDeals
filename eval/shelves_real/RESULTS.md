# Real-shelf scans: before / after (Dec 5 2026, Qwen4 at high effort)

Run with `python3 scripts/shelf_eval.py run --token T --label L`. The set is 8 real shelves: 4 Ray-Ban Display
thrift stills and 4 retail phone photos, with 99 hand-labelled products and 19 readable shelf tags (`truth.json`).

| | before | after (round 1) | round 2 | round 3 | final |
|---|---|---|---|---|---|
| Retail products found (of 49) | 30 | 37 | 40 | 40 | 36 |
| Glasses products found (of 50) | 17 | 22 | – | – | 19 |
| Funko Pops named (of 18 readable boxes) | 3 | 9 | – | – | 6 |
| Tags right / wrong (of 19) | 6 / 5 | 7 / 4 | 9 / 5 | 9 / 4 | **10 / 5** |
| False deals (BUY/MAYBE on full-price retail stock) | 6 | 4 | 1 | 1 | **0** |
| Retail scan time, 4 shelves (s) | 759 | 600 | 367 | 373 | 508 |

Rounds 2 and 3 re-ran the retail shelves only. Results vary by about ±3 products from run to run.
Thrift-style synthetic shelves (`scripts/aisle_eval.py`): 19/24 found and 9/18 tags, against a gate baseline of 18 and 9.

## What changed
- **Labels in each product's own column.** On retail shelves, one pass reads every shelf-edge and hook label for the
  whole photo. Each product takes the label below it, or above it only when it hangs from a hook. A label whose
  specific words contradict the product is skipped.
  - Before, the price came from whatever label sat in the crop's margin: a $250 racing wheel got $29, and a booster
    box got a $5.99 single-pack hook label.
- **Telling retail from thrift.** A shelf counts as retail when it has 3 or more labels and most of them sit outside
  the item boxes. Thrift stickers sit on the item and keep the old path.
- **Missing cents.** E-ink labels print cents as small raised digits. Where most of a shelf's labels end in .99, a
  whole-dollar reading gets .99.
- **Retail guard.** On new retail stock, an eBay estimate of 2x the shelf price or more becomes CHECK (numbers kept):
  it was always a wrong label or comps of a bigger product (Joy-Con 2 priced as console bundles, a single Commander
  deck as the set of four).
- **More of each shelf.** Up to 30 items per photo (was 15), and 12 model calls in parallel (was 8).
- **Readable crops.** Small item crops are enlarged to 768 px (was 320), and boxed collectibles are read by the
  character name and number on the box ("Pocahontas #1017").
- **Bundles.** Comps no longer exclude a word that is in the item's own name (MTG "Bundle" products had 0 comps).

## Still weak
- The jewelry pegboard: the model boxes 0–1 items on a wall of dozens of small things.
- Funko names vary from run to run (6–9 of 18). The 2022 Fall Convention glitter Zero (a limited edition of 3,000,
  probably the one real find on that wall) was never named.
- Some labels still go to the neighbouring column, e.g. the Lorwyn deck once took the Star Trek deck's $74.99.
- eBay cost: about 4 Browse calls per item, so a 30-item shelf uses ~120 of the 5,000 daily calls.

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

## Round 2: Funko boxes (same day)
The model had been reading the boxes all along. On the Funko wall it read name and number on 15 of the 16 boxes it
detected ("ZERO / 71 / GLITTER"), but it put them in `key_text` and answered model "Pop", so the eBay search was a
generic "Funko Pop vinyl figure".

| Funko wall, 3 runs each | named (of 18) |
|---|---|
| Start of the day | 3 |
| Round 1 (bigger crops, collectible prompt) | 6–9 |
| Name and number taken from the box text | 8–10 |
| …applied after the brand is known (look-alikes are often what says "Funko") | 13–17 |
| …plus a second detection pass in quarters on dense shelves | 15–16 |
| …plus up to 40 items per shelf (Kronk, the smallest box, had been cut at 30) | **15–17** |

Other changes in this round:
- The clean-up step dropped boxes under 1.2% of the frame as "stickers". A boxed figure in a wide glasses shot is
  about 1%, so the threshold is now 0.6%. Price stickers are under 0.5%.

All 8 shelves, final code: products found **83/99** (retail 47/49, glasses 36/50), tags 10 right / 4 wrong of 19,
0 false deals. Costs: 21 minutes for the 8 shelves and ~370 eBay calls. Synthetic thrift shelves: 19/24 found,
10/18 tags (baseline 18 and 9).

What the Funko wall is worth on eBay (median asks, not sold prices):
- Sung Jinwoo #1982: $14.99 sticker → about $66 (MAYBE, about $24 profit)
- Zero Glitter 2022 Fall Convention #71: no sticker read → about $78 (CHECK)
- General Franky #1776: $14.99 → about $50 (MAYBE)
- The rest: $15–35, roughly break-even at the sticker price.

## Still weak
- The jewelry pegboard: the model boxes 0–1 items on a wall of dozens of small things.
- Funko wall: 1–3 boxes are still missed per run, a different set each time (detection varies, and two neighbouring
  boxes sometimes get merged into one).
- Bullseye #1546 was searched with an actor's name read off the box ("Wilson Bethel Signed"), so its comps are
  probably signed copies.
- Thrift shelves have no too-good guard: a $34.99 leather pouch was called BUY against $340 comps, almost certainly
  the wrong comps.
- Some labels still go to the neighbouring column, e.g. the Lorwyn deck once took the Star Trek deck's $74.99.
- eBay cost: about 4.5 Browse calls per item, so a full 40-item shelf uses ~180 of the 5,000 daily calls.

# Card recognition A/B: card-vlm vs Qwen4 at high effort (Dec 5 2026)

**Decision: Qwen4-35B-A3B NVFP4 at `reasoning_effort: "high"` replaces card-vlm (Qwen3-VL-30B-A3B FP8).**
It reads more of every printed field on real photos and finds the right printing slightly more often. It is 2–4x slower
per card, which the user accepted on Dec 5 ("speed is less important, what we really need is smarter scans").

## Setup
- Script: `scripts/card_ab_eval.py`, run inside the api container through the app's own card path
  (`vision.read_local` + `pipeline.identify`, DINOv3 image match included; no Claude, no eBay).
- Photos: 276 with known answers.
  - **seller:** 237 real eBay listing photos (LeoTri eval-ebay, English singles, 74 of them graded slabs).
  - **glasses:** 39 photos: 5 real Ray-Ban Display stills (dim room, toploader, too close) and 34 scans composited into
    glasses frames (angle, glare, blur, JPEG).
- Truth: the catalog record of each card id. A field counts as right on an exact normalized match with any accepted
  printing.
- Condition is not scored: none of these photos has a known condition grade.
- Same client code for both models; only the env changes.
  - Qwen4 calls carry `reasoning_effort: "high"`, max_tokens of at least 16k, a 300 s timeout, and one retry on a
    cut-off reply or CJK slip.
  - The earlier Dec 3 trial ran the FP8 build with thinking off. It read cards a little better but was rejected for
    Deals.
- Servers ran one at a time: card-vlm, then cardscout-qwen4 (`vlm-qwen4` in compose).

## Memory (server alone, measured as the MemAvailable drop)
| | card-vlm | Qwen4 NVFP4 |
|---|---|---|
| Memory | 53 GB (`--gpu-memory-utilization 0.36`) | 59 GB (0.45; 1.35M-token fp8 KV cache) |
| Startup | ~3 min | ~2 min |

## Single stream (20 seller photos, one card at a time: what one wearer feels)
| | qwen3vl-solo (card-vlm, effort -, 1 parallel) | qwen4-high-solo (card-qwen4, effort high, 1 parallel) |
|---|---|---|
| all name (of 20) | 18 (90%) | 20 (100%) |
| all number (of 20) | 17 (85%) | 17 (85%) |
| all printing (of 20) | 20 (100%) | 20 (100%) |
| all read_p50_s | 3.7 | 14.6 |
| all read_p95_s | 6.8 | 54.1 |
| all tokens_p50 | 160 | 997 |

## Full set, 8 cards in parallel
| | qwen3vl (card-vlm, effort -, 8 parallel) | qwen4-high (card-qwen4, effort high, 8 parallel) |
|---|---|---|
| all name (of 276) | 241 (87%) | 254 (92%) |
| all number (of 276) | 207 (75%) | 217 (79%) |
| all set_total (of 276) | 202 (73%) | 212 (77%) |
| all set_name (of 276) | 21 (8%) | 67 (24%) |
| all hp (of 276) | 190 (69%) | 186 (67%) |
| all printing (of 276) | 262 (95%) | 264 (96%) |
| all wrong_confident | 1 | 2 |
| all json_valid | 300/300 | 315/315 |
| all errors | 0 | 1 |
| all read_p50_s | 14.8 | 28.8 |
| all read_p95_s | 24.9 | 68.9 |
| all total_p50_s | 15.2 | 29.2 |
| all total_p95_s | 25.2 | 69.2 |
| all tokens_p50 | 163 | 877 |
| seller name (of 237) | 209 (88%) | 224 (95%) |
| seller number (of 237) | 203 (86%) | 214 (90%) |
| seller set_total (of 237) | 197 (83%) | 208 (88%) |
| seller set_name (of 237) | 16 (7%) | 63 (27%) |
| seller hp (of 237) | 159 (67%) | 162 (68%) |
| seller printing (of 237) | 228 (96%) | 234 (99%) |
| seller wrong_confident | 1 | 1 |
| seller json_valid | 261/261 | 276/276 |
| seller errors | 0 | 1 |
| seller read_p50_s | 14.5 | 28.3 |
| seller read_p95_s | 24.9 | 68.9 |
| seller total_p50_s | 14.9 | 28.9 |
| seller total_p95_s | 25.3 | 69.2 |
| seller tokens_p50 | 161 | 854 |
| glasses name (of 39) | 32 (82%) | 30 (77%) |
| glasses number (of 39) | 4 (10%) | 3 (8%) |
| glasses set_total (of 39) | 5 (13%) | 4 (10%) |
| glasses set_name (of 39) | 5 (13%) | 4 (10%) |
| glasses hp (of 39) | 31 (79%) | 24 (62%) |
| glasses printing (of 39) | 34 (87%) | 30 (77%) |
| glasses wrong_confident | 0 | 1 |
| glasses json_valid | 39/39 | 39/39 |
| glasses errors | 0 | 0 |
| glasses read_p50_s | 19.1 | 30.8 |
| glasses read_p95_s | 23.9 | 70.2 |
| glasses total_p50_s | 19.6 | 32.0 |
| glasses total_p95_s | 25.1 | 70.5 |
| glasses tokens_p50 | 185 | 926 |
| wall time (s) | 567.7 | 1211.9 |

## What the numbers say
- **Seller photos (phone/listing quality):**
  - Qwen4 is better on every printed field: name 95% vs 88%, number 90% vs 86%, set total 88% vs 83%, set name 27% vs 7%.
  - It gets the final printing right 234/237 vs 228/237.
- **Glasses photos:** Qwen4 is worse: 30/39 vs 34/39.
  - Its card boxes come out narrow, cutting off a quarter to a third of the card, so the read sees a cut-off card.
  - Widening the margin from 6% to 25% did not help (still 30/39, `cardab_qwen4-high-glasses-pad25.json`), so the
    margin was reverted. Its latency is not comparable: card-vlm was started by mistake alongside Qwen4 during
    that run, because compose still listed it as an api dependency. That is fixed, and all other runs had one server.
  - Both models read almost no collector numbers on glasses frames (4 and 3 of 39): image matching carries that set.
- **Overall:**
  - Name 254 vs 241 and printing 264 vs 262.
  - Confident-wrong picks: 2 vs 1. Each is a single card: a Solgaleo GX promo "a" variant (both models picked the
    same wrong one) and a Jungle Pikachu on glasses.
  - JSON was valid on every call for both.
- **Speed:**
  - Qwen4 thinks ~900 tokens per card versus card-vlm's ~160 without thinking.
  - One card at a time: 14.6 s p50 / 54 s p95 versus 3.7 / 6.8 s.
  - One Qwen4 call hit the 300 s timeout under 8-way load (1 of 276).

## Known costs of the switch
- One local model serves everything, so Deals (thrift items, shelves), everyday mode and chat now also think at high
  effort.
  - They will be slower but should be smarter. The regression gate was not re-run on Qwen4 in this session.
- Live-caption translation was tuned for a 20 s timeout. At high effort it gets the 300 s reasoning floor.

## Roll back to card-vlm
```bash
docker compose stop vlm-qwen4
docker compose --profile card-vlm up -d vlm
```
Then add to `.env`, and re-create the api with `docker compose up -d api`:
```
LOCAL_VLM_URL=http://vlm:8000/v1
LOCAL_VLM_MODEL=card-vlm
LOCAL_VLM_REASONING_EFFORT=
```
Never run both servers together.

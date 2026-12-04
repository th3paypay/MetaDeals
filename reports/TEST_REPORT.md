# Test report: 2026-12-02

All commands were run on the DGX Spark against the running Docker stack (`docker compose`: api, mcp, db).

| Suite | Command | Result |
|---|---|---|
| Backend offline (units, API, auth, routing, image matching, eBay approval gate, MCP) | `docker compose run --rm -T api pytest` | **60 passed** ([pytest-offline.txt](pytest-offline.txt)) |
| Backend live (real TCGdex, FX, eBay read-only) | `docker compose run --rm -T api pytest -m live` | **7 passed** ([pytest-live.txt](pytest-live.txt)) |
| Phase D end-to-end, 11 steps, live stack | `scripts/e2e_acceptance.py` | **11/11 without failure**: 10 PASS, 1 PARTIAL (sold comps not in eBay's public API); step 9 is a live Claude review via the subscription ([e2e-latest.md](e2e-latest.md)) |
| MCP over streamable HTTP | `scripts/mcp_smoke.py` | **pass**: 12 tools, live search/prices/offer ([mcp-smoke.txt](mcp-smoke.txt)) |
| Claude via subscription | `cardscout-claude-login --check` | **pass**: text (Haiku 5.5), JSON, image read (Sonnet 5.5, inline image) |
| eBay listing dry run (real eBay, nothing listed) | `POST /api/v1/listings/{id}/verify` | **eBay Ack: Warning** (Authenticity Guarantee notice); insertion fee $0.35 |
| Android `:core` unit tests | `./gradlew :core:test` | **50 passed** |
| Android Meta SDK code vs real `mwdat` 1.1.0 artifacts | `./gradlew :hardware-meta:compileDebugKotlin` | **compiles** |
| Simulator UI at 375 px (browser pane) | manual | scan, HUD paging, eBay draft panel, cancel: **work** |

## Model benchmark (Spark, 30 real cards; see `eval/RESULTS.md`)

| Setup | Glasses-quality photos, exact printing | Median scan | Notes |
|---|---|---|---|
| Qwen3-VL-30B-A3B text reading | 22/30 | 7.2 s | |
| Qwen3.6-35B-A3B-FP8 (official) text reading | 20/30 | 8.4 s | 26/30 on clean scans |
| Qwen3.8 Flash Next NVFP4 (Mia recipe v1.2.7) text reading | 23/30 | 8.9 s | 26/30 on clean scans; whole Spark (min 18 GiB free); 1 confident mistake (Expedition Charizard read as Base Set) |
| Qwen3.8-27B-FP8 | — | — | out on speed: 7.5 tok/s, 20+ s per card |
| **Qwen3-VL + DINOv3 image matching (chosen)** | **28/30** | **6.6 s** | no confident mistakes; 8/30 would go to Claude at the 0.8 threshold |

**Version 2 (whole-catalog index, OpenCV straightening, geometric re-ranking, progressive results):** 30/30 single cards correct, 0 confident mistakes, Claude needed up front for 2–3/30. A scan without Claude takes 4.0–5.0 s on its own, or a 5.4 s median when scanning back to back.

**Binder / table mode (`eval/multi`, 12 synthetic scenes, 104 cards):** every card detected. 52/52 identified at phone resolution, 48/52 at glasses resolution, 0 confident mistakes, 5–7 s per scene.

The glasses photos are synthetic degradations of official scans in a 720×1280 frame, not real photos (`eval/README.md`).

## Not passed / not tested, and why

- **Claude (subscription via `claude -p`)**: the CLI runs in the app container and reaches Anthropic with a subscription (OAuth) token. A deliberately fake token was rejected with a clear 401 in 3 s, and the API key and base URL were confirmed stripped. A real call, structured output and image input are untested until you run `scripts/claude-login.sh`, which runs those checks.
- **Comparable sales**: PARTIAL. There are no individual sold listings, because eBay's sold API is restricted. The app shows Cardmarket average sale prices and live eBay asks instead, each labelled as such.
- **eBay live listing (AddFixedPriceItem), picture upload and promotion**: tested only with a mocked eBay (call order, APPROVE gate, no double-listing, Verify failure stops). Nothing was listed on the real account; per `ebay_actions`, the only real write-path calls were 2 dry-run Verifies.
- **Promoted Listings**: campaign <campaign-id> is ENDED, so promotion is skipped.
- **Android APK**: not built here (aapt2 doesn't run on aarch64). Use the example CI workflow or an x86-64 machine. The app UI has never been launched.
- **Glasses hardware**: nothing physical tested. See `HARDWARE_SETUP.md` and `HardwareAcceptanceTest`.

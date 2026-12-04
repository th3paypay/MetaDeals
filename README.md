# Card Scout: Pokémon card deal hunting for Meta Ray-Ban Display

You point your glasses (or, until they arrive, your phone) at a card and get back the exact printing, live market prices, comparable sales, a condition read, opening/target/max offers and a BUY / NEGOTIATE / PASS / UNSURE call, rendered as the 600×600 monocular HUD.

```
 Android phone ──(LAN / Tailscale)──▶ DGX Spark :8088  FastAPI ─┬─ Postgres (scans, sessions, tokens)
 (simulator page today,                                         ├─ Claude: vision ID + condition, agent review
  companion app later) ◀── HUD JSON ──                          ├─ TCGdex: catalog + TCGplayer/Cardmarket prices
                                                                ├─ eBay / PriceCharting (when keys exist)
 MCP clients ──────────────────────▶ DGX Spark :8089/mcp  (same tools, localhost only)
```

## Run it

```bash
./scripts/setup.sh          # once: writes .env with random secrets
docker compose up -d --build
```

- Simulator (phone): `http://192.168.1.50:8088/sim/` on the same Wi-Fi, or `http://100.64.0.10:8088/sim/` over Tailscale.
- Admin: `/admin/` (user `admin`, password in `.env` → `ADMIN_PASSWORD`). **Devices → Create pairing code** shows a QR code. Scan it with the phone to open the simulator already paired.
- API docs: `/docs`.
- MCP: `http://127.0.0.1:8089/mcp` (streamable HTTP), or stdio: `docker compose exec -T mcp python -m app.mcp_server`.

## How a card gets identified (all on the Spark unless noted)

1. **Find and straighten the card:** OpenCV contour plus perspective warp, about 10 ms; the local model's bounding box is the fallback.
2. **Read it:** Qwen3-VL reads name, finish and condition from the straightened card (fewer pixels, so faster), while a zoomed pass reads the collector number.
3. **Match it:** DINOv3 compares the card with a **whole-catalog index of 19,800 physical cards** (`python -m app.index_build`; TCG Pocket excluded). The name the model read is a cross-check, not a filter.
4. **Verify it:** ORB plus RANSAC geometric matching re-ranks the top candidates. The true card scores 440–930 matching points against about 50 for wrong ones, and that becomes the confidence score.
5. **Only if still unsure (under 0.8):** Claude Sonnet via your subscription.
6. **Answer fast, refine after:** ID, price and offers are returned first (about 4–5 s). The Claude high-value review and the local talking points land a few seconds later, and the HUD shows "Claude checking…" until then.

These ideas come from open-source and commercial scanners: OpenCV warp from PokVault, whole-catalog embedding search from PokVault and PokeScope, DINOv3 per the ILIAS retrieval benchmark, geometric re-ranking per LightGlue/AMES, and the vLLM tips from vLLM's DGX Spark guide.

**Binder pages and card-show tables:** use "🗂 Binder / table" in the simulator, say "scan the binder" / "scan this table", or call `POST /api/v1/scans/multi`.
1. The local model boxes every whole card, and OpenCV finds each card's exact outline inside its box.
2. Each card is identified by image and geometry (no per-card language-model call) and priced in parallel.
3. The HUD lists the most valuable cards by position ("R1C3 Latias ☆ $1,800"), with unsure ones marked "?".

On synthetic 3×3 binder pages and 8–9-card tables, it identified 52/52 cards at phone resolution and 48/52 at glasses resolution, with no confident mistakes, in 5–7 s per scene.

## Which model does what (local first; Claude only when it pays off)

| Step | Default | Claude (your subscription, via `claude -p`) |
|---|---|---|
| Read the card photo: name, holo, condition, card crop | **Local** Qwen3-VL-30B-A3B on the Spark (`vlm` service), plus a zoomed second read of the collector number | — |
| Pick the exact printing | **Local** image matching: DINOv3 (`embed` service) compares the cropped photo with every same-name printing's official image; the number reads break ties | **Sonnet**, only when ID confidence is under 80% (near-tied printings, low similarity, no catalog match) |
| Valuable card check | none | **Sonnet** second look at identity and condition for cards worth $150 or more (`CLAUDE_REVIEW_MIN_USD`) |
| Identity referee | TCGdex catalog: a read only counts if a real printing matches it | — |
| Prices, comps, offers, verdict | deterministic code and live data, no LLM | — |
| HUD summary and talking points | **local** model (given the numbers; cannot change them) | — |
| eBay assistant ("any offers?") | **local** model with read-only store tools | **Haiku** with the same read-only tools via MCP, if the local model is down |

Why image matching: on a 720×1280 glasses frame the collector number is a few pixels tall, and no language model reads pixels that aren't there. Benchmark on 30 cards (`eval/RESULTS.md`): text reading alone gets 20–23/30 right whichever model is used (Qwen3-VL, Qwen3.6-35B-A3B, Qwen3.8 Flash Next), and image matching gets **28/30 at 6.6 s**. At the 0.8 threshold none of the misses is confident, so each one goes to Claude.

Each scan records which models it used in `identification.route`, e.g. `["local"]` or `["local", "claude review ($979 card)"]`.

**Turn on Claude (subscription):** run this in a terminal on the Spark (SSH is fine). It walks you through signing in, saves the token securely, and proves Claude works:
```bash
scripts/claude-login.sh
```
1. It runs `claude setup-token` in the app container. You open the link and sign in yourself.
2. You paste the token. Input is hidden, and the token is written to `~/.config/cardscout/secrets/claude_oauth_token`: mode 600, folder 700, outside this project, never in `.env`, never on a command line. Docker mounts it read-only into the app, which runs as your uid.
3. It runs a live check of a text reply, a structured JSON reply, and reading text from an image through `claude -p`. It confirms that any `ANTHROPIC_API_KEY` or base URL is stripped, so the subscription is always what's used.

Re-check any time with `scripts/claude-login.sh --check`. To revoke, empty the file (`: > ~/.config/cardscout/secrets/claude_oauth_token`). Admin → Integrations and `/api/v1/health` show the status.

### Manual actions you still need to take

| What | Why | How |
|---|---|---|
| **Claude token (subscription)** | Claude is the escalation path for unclear and high-value cards. Without it, everything runs on the local model. | `scripts/claude-login.sh` on the Spark |
| eBay keys (optional) | Active eBay listings (asks) | developer.ebay.com → production keyset → `EBAY_CLIENT_ID`, `EBAY_CLIENT_SECRET` |
| eBay Marketplace Insights (optional) | Individual sold listings. This is a restricted API, and eBay must approve your app. | Apply in the eBay developer portal; once approved set `EBAY_MARKETPLACE_INSIGHTS=true` |
| PriceCharting (optional, paid) | Ungraded/graded price guide | `PRICECHARTING_TOKEN` |
| Telegram reports (optional) | Every glasses/phone card, deal and shelf scan posted to a group: photo, market value, comps, offer range, similar listings | Bot from @BotFather, added to the group → `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` in `.env` |
| Camera/voice on the phone over HTTPS (optional) | The live camera preview and speech recognition need a secure page. Photo capture and typed commands work over plain HTTP. | e.g. `tailscale serve --bg --https=8443 http://127.0.0.1:8088` (changes your Tailscale config, so it's your call) |

## eBay: list straight from the glasses (your store)

Say **"list it"** after a scan (or "list it for 120"). The HUD shows a preview: title, price, Best Offer floor, condition, shipping and after-fee net.
You can adjust it by voice with "price 110", "floor 90", "condition LP" or "free shipping". Then say **"APPROVE"** to publish, or "cancel".
The simulator has the same flow on the phone, plus a **Check with eBay (dry run)** button.

These guarantees are enforced in code (`backend/app/services/listings.py`), not just in a prompt:
- Nothing is sent to eBay until the exact word APPROVE arrives for the exact preview shown (preview hash), within 15 minutes. A repeated "approve" can't double-list.
- On approve, the steps are: UploadSiteHostedPictures (your photo), then VerifyAddFixedPriceItem, then AddFixedPriceItem, then GetItem. It stops at the first failure and returns the item ID and link. Every call is logged in the `ebay_actions` table.
- Listing fields:
  - Condition: NM, LP or MP only, entered by you or read by Claude with at least 60% confidence; Condition 4000 with descriptor 40001.
  - Category 183454, GTC listing, Best Offer on, floor sent as `MinimumBestOfferPrice`.
  - Your business policies, with free shipping at $20 and up.
  - Location is "Springfield, Illinois" (city/state only).
  - Policy 247407044024 is never used.
- Promoted Listings at 5% for items $80 and up, only while the campaign is RUNNING. Campaign <campaign-id> is currently **ENDED**, so promotion is skipped and the preview says so.
- The Claude eBay assistant ("any offers", "my listings", "sales", or free-form questions) and the MCP tools are read-only. MCP can create drafts but cannot publish.
- Credentials: `~/.config/cardscout/secrets/ebay.json` (mode 600, outside this folder) is mounted read-only into the containers, which run as your uid. OAuth access tokens are refreshed in memory and never written back. Tests are pinned to a fake secrets path.
- Not available through the API: sold comps (eBay restricts them), eBay Live, responding to offers, and revising/ending listings. Revise, end and offer responses aren't built yet; do those in eBay.

## Everyday mode: ask Scout anything

The glasses have two modes, switched in the app's top bar. **Deals** is the card, item and eBay scanner. **Everyday** is
Scout, a general assistant. In everyday mode a pinch takes a photo and asks about it; otherwise you just talk.

| Say | What happens | Brain |
|---|---|---|
| "What's this?" (or just pinch) | Names the thing (species, make and model, era), adds useful facts and one fun fact | Spark |
| "Read this" / "Translate this" | Reads, summarizes or translates signs, menus, letters and labels | Spark |
| "How do I …" | Step-by-step, one step per card; swipe for the next | Spark |
| "Split it 4 ways, 20% tip" | Reads the receipt; **Python** does the math (tip on the pre-tax subtotal, rounded up a cent) | Spark + math |
| "How many calories is this?" | Estimate with ranges, labelled as an estimate | Spark |
| "Remember I parked on level 3" | Saves the note and the photo with a caption | Spark |
| "Where did I park?" | Answers only from your saved notes ("not in my notes" otherwise) | Spark |
| "What's the weather tomorrow?" / news / hours / scores | Anything current goes to Claude Haiku with web search | Claude + web |
| "Think hard: …" | Claude Sonnet with web search | Claude |
| "Price it" | Hands the last photo to the deal scanner (eBay comps, flip math) | Spark + eBay |
| "Who is this?" | Declines. Scout never identifies people from their face | none |

How it decides: the Spark answers first (about 3-4 s). If it is unsure (confidence < 0.55) or says it needs current
facts, the answer shows at once and Claude improves it in the background ("checking with Claude…"). Questions that
obviously need the web skip straight to Claude, and the HUD shows a "Thinking…" card until the answer lands (10-20 s).
Follow-ups work: "how old is it?" right after "what's this?" reuses the photo and the conversation. The "Spark only"
switch (or `claude=false`) keeps everything local.

API: `POST /api/v1/life` (form: `text`, optional `image`, `session_id`, `claude`), `GET /api/v1/life/{id}` (poll while
`pending`), `GET/DELETE /api/v1/memories`. `POST /api/v1/voice` takes `"mode": "life"`, and in deals mode anything it
doesn't recognise falls through to Scout. Eval: `scripts/life_eval.py` (Spark only, free; part of the regression gate).

### Barcodes, listing photos and live captions

- **Barcodes:** any UPC/EAN/ISBN in a photo is read with zxing-cpp (no model, milliseconds) and looked up for free:
  books via Open Library's search index (Google Books as a backup), groceries via Open Food Facts, everything else
  via UPCitemdb's free trial (capped at 95/day). Lookups are cached on disk. Item scans then also search eBay by the
  exact GTIN, so book and boxed-product comps are the same product, and Everyday "what's this?" gets the exact title.
- **Listing photos:** item drafts get a cutout of the item on pure white (BiRefNet, MIT, ~0.3 s on the Spark's GPU)
  as the main eBay photo, with your real photo second. Fuzzy masks are rejected and the original photo is used.
- **Live captions / translation:** say "captions on", "translate this conversation" or "translate to Spanish", or tap
  Live captions in the app. The mic streams 1 s chunks of 16 kHz audio to `POST /api/v1/captions`. Whisper
  large-v3-turbo (MIT) transcribes on the Spark at about 0.2 s per chunk, and finished lines in another language are
  translated by the local model. The HUD shows rolling lines with no headline, the current words at the end. Say
  "stop captions" or double-pinch to end. Nothing leaves the Spark.

Whisper and BiRefNet live in the existing `embed` GPU service, are loaded on first use from the Hugging Face cache
(`~/.cache/huggingface`, mounted read-only and offline), and add ~2.5 GB of GPU memory once loaded.

## Where the data comes from (and what is never invented)

- **Catalog + identification**: Claude reads the name, collector number, set total, set symbol and holo pattern, then TCGdex ranks the matching printings. Identification confidence combines Claude's read confidence with the catalog match.
- **Market prices**: TCGplayer and Cardmarket prices from TCGdex, refreshed daily, with timestamps shown. EUR is converted to USD at the ECB rate (frankfurter.dev). The reference price is TCGplayer market for the matched variant, falling back to Cardmarket trend.
- **Comparable sales**: Individual sold listings only come from eBay Marketplace Insights. Without it, the app shows Cardmarket's published *average sale prices* labelled `aggregate_sold_average`, plus active eBay listings labelled `active_listing` when eBay keys exist. Nothing is labelled "sold" unless it is a sale.
- **Offers**: a deterministic calculator (`backend/app/services/offer.py`): reference × condition multiplier, minus fees and fixed costs, with target/minimum margins and an uncertainty haircut. The assumptions are in `.env`. Claude never sets the numbers; it reviews the evidence, can call tools to re-check identity, and writes the verdict and talking points.
- Test fixtures are recorded snapshots used only by unit tests, labelled in `backend/tests/fixtures/README.md`.

## Tests

```bash
docker compose run --rm -T api pytest              # offline: units, API, auth, mocked Claude, MCP
docker compose run --rm -T api pytest -m live      # real TCGdex/FX calls
CARDSCOUT_TOKEN=cs_… python3 scripts/e2e_acceptance.py   # Phase D steps 1-11 against the running stack
python3 scripts/mcp_smoke.py                       # MCP over HTTP (needs `pip install mcp==2.3.0`)
```

Results: `reports/TEST_REPORT.md`.

## Layout

```
backend/app/        FastAPI app: routers/, services/ (catalog, pricing, comps, vision, agent, offer, display, pipeline, voice, tools), mcp_server.py
backend/app/static/ sim/ (phone glasses simulator), admin/ (dashboard)
backend/tests/      pytest suite + recorded fixtures
android/            Kotlin companion app with hardware abstraction layer (mock + Meta DAT)
docs/               Meta Wearables DAT research notes
HARDWARE_SETUP.md   checklist for when the glasses arrive
scripts/            setup, e2e acceptance, MCP smoke test
```

## License

The code is MIT licensed (see [LICENSE](LICENSE)): use, change and share it freely.
Not covered by that license: Pokémon card images and names (© Nintendo / Creatures / GAME FREAK / The Pokémon Company),
which appear in the synthetic test scenes under `eval/multi/` and the mock sample card, and the Meta Wearables Device
Access Toolkit, which the Android app downloads under Meta's own terms. Card Scout is not affiliated with Nintendo,
The Pokémon Company, Meta or eBay.

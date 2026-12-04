# End-to-end acceptance — 20261202T203705Z

Backend: `http://127.0.0.1:8088` · Claude: configured (subscription, sonnet)

| # | Step | Result | Detail |
|---|---|---|---|
| 1 | Open the companion app (simulator served, backend healthy) | **PASS** | health=ok claude=configured (subscription, sonnet) simulator page served |
| 2 | Upload or photograph a card | **PASS** | 332716 bytes from eval/images/swsh7-215_clean.png |
| 3 | Send the image to the DGX Spark | **PASS** | scan 7a7d2682a31b4c0da112cb88eb30b6c5 status=complete in 3654ms |
| 4 | Identify exact card and printing | **PASS** | Umbreon VMAX None #215/None (swsh7-215) via local_vision+hint, conf 0.59 |
| 5 | Retrieve real market data | **PASS** | reference $2004.2 — TCGplayer market price (holofoil), updated 2026-12-02; capped at eBay median ask $2,004.20 (52 ungraded listings) [catalog offline: local index (no catalog record, no catalog prices)]; 6 live price points |
| 6 | Retrieve comparable sales | **PARTIAL** | 6 items ['active_listing']; No individual sold listings: eBay sold prices are not in the public API (Marketplace Insights is restricted; set EBAY_MARKETPLACE_INSIGHTS=true if eBay approves it) |
| 7 | Evaluate visible condition and uncertainty | **PASS** | NM (0.8) issues=['glare on top', 'slight crease right edge', 'whitening bottom-left'] |
| 8 | Calculate opening, target and maximum offers | **PASS** | open $740.0 / target $930.0 / max $1125.0 |
| 9 | Receive Claude's recommendation | **PASS** | route ['local', 'claude review ($2,004 card)']; Claude review agrees=True; PASS: Asking $1500 exceeds max $1020; pass due to overpricing. |
| 10 | Render the simulated glasses display | **PASS** | {"page1": {"layout": "scan_result", "headline": "Umbreon VMAX", "subhead": "#215 \u00b7 normal (model read; check)", "lines": ["Market $2,004", "Open $670  Target $840", "Max $1,020", "Asking $1,500"] |
| 11 | Save the scan and retrieve it later | **PASS** | history has scan, reload ok, image 222062 bytes, voice re-price -> BUY |

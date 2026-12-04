"""API contract shared by the simulator, the Android app and the MCP tools."""

from typing import Literal

from pydantic import BaseModel, Field

Verdict = Literal["BUY", "NEGOTIATE", "PASS", "UNSURE"]
Accent = Literal["green", "amber", "red", "blue", "violet", "teal"]


class Display(BaseModel):
    """One screen of the 600x600 monocular glasses HUD."""

    layout: Literal["scan_result", "message", "error", "step", "captions", "list", "confirm"] = "message"
    headline: str
    subhead: str | None = None
    lines: list[str] = Field(default_factory=list)
    verdict: str | None = None
    accent: Accent = "blue"
    footer: str | None = None
    kicker: str | None = None  # small label above the headline, e.g. "LOOK · SPARK"
    icon: str | None = None  # skill glyph name (eye, text, globe, spark, list, calc, leaf, bookmark, shield)
    hero: str | None = None  # glance cards: the one big number (a price, a total)
    action: str | None = None  # glance cards: a contextual button the glasses offer ("price": price it on eBay)


class Card(BaseModel):
    name: str
    set_name: str | None = None
    set_id: str | None = None
    number: str | None = None
    set_total: int | None = None
    rarity: str | None = None
    variant: str | None = None
    catalog_id: str | None = None
    image_url: str | None = None


class Identification(BaseModel):
    confidence: float = 0.0
    method: str = "none"
    read: dict | None = None  # what the vision model read off the card
    alternatives: list[dict] = Field(default_factory=list)
    query: dict | None = None
    agent_correction: dict | None = None
    route: list[str] = Field(default_factory=list)  # which models were used, e.g. ["local", "claude review ($978 card)"]
    claude_review: dict | None = None
    unconfirmed_pick: dict | None = None  # recognised, but the catalog couldn't confirm it (outage)


class PricePoint(BaseModel):
    source: str
    currency: str
    price: float
    price_type: str
    variant: str | None = None
    updated_at: str | None = None
    url: str | None = None
    price_usd: float | None = None
    is_fixture: bool = False


class Market(BaseModel):
    sources: list[PricePoint] = Field(default_factory=list)
    reference_price_usd: float | None = None
    reference_basis: str | None = None
    unavailable: list[dict] = Field(default_factory=list)
    ebay_asks: dict | None = None
    offline: bool = False  # catalog (TCGdex) unreachable; prices from a saved copy or eBay asks only


class Comp(BaseModel):
    title: str
    price: float
    currency: str
    sold_at: str | None = None
    url: str | None = None
    source: str
    kind: Literal["sold", "active_listing", "aggregate_sold_average"] = "sold"
    is_fixture: bool = False


class Comps(BaseModel):
    available: bool = False
    reason: str | None = None
    items: list[Comp] = Field(default_factory=list)


class Condition(BaseModel):
    grade_estimate: str = "unknown"
    confidence: float = 0.0
    issues: list[str] = Field(default_factory=list)
    notes: str | None = None
    centering: dict | None = None  # measured border widths: {"lr": "55/45", "tb": "60/40", "psa_cap": "PSA 9", ...}


class Offer(BaseModel):
    opening: float
    target: float
    maximum: float
    currency: str = "USD"
    basis: str
    inputs: dict = Field(default_factory=dict)


class Recommendation(BaseModel):
    verdict: Verdict = "UNSURE"
    summary: str = ""
    talking_points: list[str] = Field(default_factory=list)
    generated_by: str = "rules"
    concerns: list[str] = Field(default_factory=list)
    rule_verdict: str | None = None
    agent_trace: dict | None = None


class ScanResult(BaseModel):
    id: str
    created_at: str
    session_id: str | None = None
    source: str = "simulator"
    status: Literal["complete", "failed", "needs_review", "pending"] = "pending"
    asking_price: float | None = None
    card: Card | None = None
    identification: Identification = Field(default_factory=Identification)
    market: Market = Field(default_factory=Market)
    comps: Comps = Field(default_factory=Comps)
    condition: Condition = Field(default_factory=Condition)
    offer: Offer | None = None
    recommendation: Recommendation = Field(default_factory=Recommendation)
    display: Display
    display_pages: list[Display] = Field(default_factory=list)
    glance_pages: list[Display] = Field(default_factory=list)  # the glasses' version (services/glance.py)
    spoken: str | None = None  # the verdict in a sentence, read aloud on the glasses
    errors: list[str] = Field(default_factory=list)
    timings_ms: dict = Field(default_factory=dict)
    image_url: str | None = None
    pending: list[str] = Field(default_factory=list)  # still being refined in the background; re-fetch the scan


class SessionCreate(BaseModel):
    label: str | None = None


class SessionOut(BaseModel):
    id: str
    label: str | None
    created_at: str


class VoiceIn(BaseModel):
    text: str
    session_id: str | None = None
    scan_id: str | None = None
    draft_id: str | None = None  # listing draft currently on the HUD
    preview_hash: str | None = None  # hash of the preview on the HUD; approval must match it
    mode: Literal["deals", "life"] = "deals"  # which mode the glasses are in; "what's this?" means a card scan in deals


class VoiceOut(BaseModel):
    intent: str
    asking_price: float | None = None
    display: Display
    scan: ScanResult | None = None
    history: list[dict] | None = None
    draft: dict | None = None
    listing: dict | None = None
    reply: str | None = None
    display_pages: list[Display] | None = None
    glance_pages: list[Display] | None = None
    life: dict | None = None  # everyday-mode answer (same shape as POST /api/v1/life)
    mode: Literal["deals", "life"] | None = None  # set when the user switched modes by voice

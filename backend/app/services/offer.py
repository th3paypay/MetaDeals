"""Deterministic buying/negotiation calculator. Claude never sets the numbers; this module does."""

import math

from ..config import get_settings

# Typical raw-card price ratio versus Near Mint. Assumptions, not market data; surfaced in every result.
CONDITION_MULTIPLIER = {"NM": 1.0, "LP": 0.85, "MP": 0.70, "HP": 0.50, "DMG": 0.35, "unknown": 0.85}


def _round_price(x: float) -> float:
    if x <= 0:
        return 0.0
    if x < 20:
        return math.floor(x * 4) / 4  # quarters
    if x < 100:
        return float(math.floor(x))
    return float(math.floor(x / 5) * 5)


def calculate_offer(
    reference_price_usd: float,
    condition: str = "unknown",
    condition_confidence: float = 0.5,
    identification_confidence: float = 1.0,
    asking_price: float | None = None,
    fee_rate: float | None = None,
    fixed_cost: float | None = None,
    target_margin: float | None = None,
    minimum_margin: float | None = None,
    opening_discount: float | None = None,
) -> dict:
    s = get_settings()
    fee_rate = s.resale_fee_rate if fee_rate is None else fee_rate
    fixed_cost = s.resale_fixed_cost if fixed_cost is None else fixed_cost
    target_margin = s.target_margin if target_margin is None else target_margin
    minimum_margin = s.minimum_margin if minimum_margin is None else minimum_margin
    opening_discount = s.opening_discount if opening_discount is None else opening_discount

    cond = condition if condition in CONDITION_MULTIPLIER else "unknown"
    mult = CONDITION_MULTIPLIER[cond]
    expected_resale = reference_price_usd * mult
    net = expected_resale * (1 - fee_rate) - fixed_cost
    uncertainty = max(0.0, min(0.4, (1 - identification_confidence) * 0.5 + (1 - condition_confidence) * 0.15))

    maximum = max(0.0, net * (1 - minimum_margin) * (1 - uncertainty))
    target = max(0.0, net * (1 - target_margin) * (1 - uncertainty))
    opening = target * (1 - opening_discount)

    result = {
        "opening": _round_price(opening),
        "target": _round_price(target),
        "maximum": _round_price(maximum),
        "currency": "USD",
        "basis": (
            f"${reference_price_usd:.2f} reference x {mult:.2f} ({cond}) = ${expected_resale:.2f} resale; "
            f"minus {fee_rate:.1%} fees and ${fixed_cost:.2f} costs = ${net:.2f} net; "
            f"margins {target_margin:.0%} target / {minimum_margin:.0%} minimum; "
            f"uncertainty haircut {uncertainty:.0%}"
        ),
        "inputs": {
            "reference_price_usd": reference_price_usd, "condition": cond, "condition_multiplier": mult,
            "condition_confidence": condition_confidence, "identification_confidence": identification_confidence,
            "fee_rate": fee_rate, "fixed_cost": fixed_cost, "target_margin": target_margin,
            "minimum_margin": minimum_margin, "opening_discount": opening_discount,
            "expected_resale": round(expected_resale, 2), "net_after_fees": round(net, 2),
            "uncertainty_haircut": round(uncertainty, 3), "asking_price": asking_price,
        },
    }
    return result


def rule_verdict(offer: dict | None, asking_price: float | None, identification_confidence: float) -> tuple[str, str]:
    if offer is None:
        return "UNSURE", "No reliable market price, so no offer can be calculated."
    if identification_confidence < 0.5:
        return "UNSURE", "Card identity is uncertain; confirm set and number before buying."
    if offer["maximum"] <= 0:
        return "PASS", "Resale value does not cover fees; treat as bulk."
    if asking_price is None:
        return "NEGOTIATE", f"No asking price yet. Open at ${offer['opening']:.2f}, walk away above ${offer['maximum']:.2f}."
    if asking_price <= offer["target"]:
        return "BUY", f"Asking ${asking_price:.2f} is at or under the ${offer['target']:.2f} target."
    if asking_price <= offer["maximum"]:
        return "NEGOTIATE", f"Asking ${asking_price:.2f} is above target ${offer['target']:.2f} but under max ${offer['maximum']:.2f}."
    return "PASS", f"Asking ${asking_price:.2f} is over the ${offer['maximum']:.2f} maximum."

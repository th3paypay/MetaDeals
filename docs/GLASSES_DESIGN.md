# Glasses design

How CardScout looks and flows on the Ray-Ban Display. `docs/glance_cards.png` shows every card type, drawn from real
Spark output with `scripts/glance_preview.sh` (push a JSON list of pages to the phone as `glance_samples.json` first).

## Cards

Each card is drawn on the phone as one 600x420 image (`GlanceCard.kt`). The DAT buttons sit below it. The backend writes
the content in `services/glance.py` as `glance_pages`. The phone and simulator keep the fuller `display_pages`.

| Rule | Why |
|---|---|
| Two text tiers: big (46–60 px, medium) and hero (64–170 px) | small, thin or dim text blurs on the additive display |
| Labels are 36 px bold capitals in the accent colour | the only small text, and it is never needed to act |
| No grey text | if it is not worth full brightness, it is spoken or left on the phone |
| One hero per card | the price on a deal, the word on a home card, the answer otherwise |
| Titles are 1–4 words; a supporting line is ≤ 24 characters | it must read in one glance at 50 px |
| Black background, one accent colour, glowing line symbols | black is see-through, so the card floats |

The card types are:

- **title**: home screens and "Ask Scout"
- **progress**: Looking, Pricing, Identifying, Thinking
- **answer**
- **deal**: a hero price, the card or find, and a listing
- **list**: shelves and binder pages, with the value right-aligned
- **captions**: the newest words only
- **error**: the title plus a short next step

## Flow

- **Launch.** Say "Hey Meta, start CardScout". It takes a photo and listens.
  - "what is this?" or any question is answered by the Spark.
  - "scan cards" or "scan for deals" scans in that mode.
  - Silence shows the home card.
- **Home.** Everyday, Cards and Deals. Swipe to switch modes; a pinch looks, scans or prices.
- **Results.** Details are spoken: each scan carries `spoken`, a one-sentence verdict. The last page offers a
  contextual action next to Done:
  - **Price it** on an everyday answer about something resellable
  - **List it** on a priced card or find
- **eBay gate.** "List on eBay?" shows the price as the hero. **Cancel** holds the focus, so **Approve** takes a
  deliberate swipe and pinch.
- **Leaving.** When you leave for the glasses home, CardScout stays closed. "Hey Meta" brings it back.
- **Keep CardScout on top on the phone.** The glasses end the session about 2 s after a card shows when the phone app
  is in the background. It may be on top with the screen off. The quick-settings tile "CardScout" opens it that way.
- **Buttons.** Only DAT's native buttons can be pinched (with one marked `ActionRole.PRIMARY`). Drawn tiles in tappable
  boxes don't work. Button labels stay plain text, and the home card spells out "Pinch to …" and
  "Swipe, pinch → …" in big type.


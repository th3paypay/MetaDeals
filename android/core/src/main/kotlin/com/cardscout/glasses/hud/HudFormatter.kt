package com.cardscout.glasses.hud

import com.cardscout.glasses.model.GlassesMode
import com.cardscout.glasses.model.HudDisplay
import com.cardscout.glasses.model.HudLayout

/**
 * Keeps HUD payloads inside the glasses' constraints: 600x600 monocular display, max ~6 short
 * lines. Used by both the phone preview and the glasses renderers so they always agree.
 */
object HudFormatter {
  const val MAX_LINES = 6
  const val MAX_HEADLINE_CHARS = 26
  const val MAX_LINE_CHARS = 34

  /**
   * Everyday-mode cards (those with a [HudDisplay.kicker]) hold whole bullets that the display wraps, one idea per card:
   * a headline and at most 3 bullets (Meta Display: body >= 20-24 px on 600x600, so ~40 chars per line; Google
   * Glimmer: essential information first, few elements). Longer detail is paged by the backend, never shrunk.
   */
  const val LIFE_MAX_LINES = 3
  const val LIFE_HEADLINE_CHARS = 40
  const val LIFE_ITEM_CHARS = 120
  private const val ELLIPSIS = "…"

  fun isLife(display: HudDisplay): Boolean = !display.kicker.isNullOrBlank()

  fun normalize(display: HudDisplay): HudDisplay {
    val life = isLife(display)
    val lineMax = if (life) LIFE_ITEM_CHARS else MAX_LINE_CHARS
    return display.copy(
          // live captions have no headline: the whole card is the rolling text
          headline = if (display.layoutValue == HudLayout.CAPTIONS) display.headline.trim()
              else truncate(display.headline.ifBlank { "CardScout" }, if (life) LIFE_HEADLINE_CHARS else MAX_HEADLINE_CHARS),
          subhead = display.subhead?.trim()?.takeIf { it.isNotEmpty() }?.let { truncate(it, if (life) 44 else MAX_LINE_CHARS) },
          // list rows keep their tab ("name\tvalue"): the glasses draw the value right-aligned
          lines = display.lines.map { it.trim() }.filter { it.isNotEmpty() }.take(if (life) LIFE_MAX_LINES else MAX_LINES)
              .map { if (display.layoutValue == HudLayout.LIST) it else truncate(it, lineMax) },
          verdict = display.verdict?.trim()?.takeIf { it.isNotEmpty() }?.uppercase()?.let { truncate(it, 12) },
          footer = display.footer?.trim()?.takeIf { it.isNotEmpty() }?.let { truncate(it, MAX_LINE_CHARS) },
          accent = display.accentValue.name.lowercase(),
          kicker = display.kicker?.trim()?.takeIf { it.isNotEmpty() }?.let { truncate(it, 28) },
      )
  }

  fun truncate(text: String, max: Int): String {
    val clean = text.replace(Regex("\\s+"), " ").trim()
    return if (clean.length <= max) clean else clean.take(max - 1).trimEnd() + ELLIPSIS
  }

  fun message(headline: String, vararg lines: String, accent: String = "blue", footer: String? = null): HudDisplay =
      normalize(HudDisplay(layout = "message", headline = headline, lines = lines.toList(), accent = accent, footer = footer))

  /** A problem, said kindly and briefly: the title, and the detail only if it is short enough to read at a glance. */
  fun error(headline: String, detail: String?): HudDisplay {
    val short = detail?.trim()?.takeIf { it.isNotEmpty() && it.length <= 26 && !it.contains('(') }
    return HudDisplay(layout = "error", kicker = "PROBLEM", icon = "warning", accent = "amber", headline = truncate(headline, 28),
        lines = listOf(short ?: "Pinch to try again"))
  }

  /** Working on it: a glowing symbol and one word ("Looking", "Pricing"); no spinner, no buttons. */
  fun progress(word: String, icon: String = "spark", accent: String = "violet", hint: String? = null): HudDisplay =
      HudDisplay(layout = "progress", kicker = word.uppercase(), icon = icon, accent = accent, headline = word,
          lines = listOfNotNull(hint))

  /**
   * Home card for a mode. The modes sit side by side like Meta's own home tabs: on a home card a swipe switches mode
   * (elsewhere it pages). Same text as the backend's `life.mode_card`.
   */
  fun home(mode: GlassesMode): HudDisplay {
    // no page dots: the modes aren't pages you can swipe between, the second button switches (verified confusing)
    return when (mode) {
      // One symbol, one word, one hint: read at a glance (the glasses draw these big, see GlanceCard)
      GlassesMode.LIFE -> HudDisplay(layout = "title", kicker = "EVERYDAY", icon = "spark", accent = "violet",
          headline = "Everyday", lines = listOf("Pinch to look", "Swipe, pinch → ${mode.next().label}"))
      GlassesMode.CARDS -> HudDisplay(layout = "title", kicker = "CARDS", icon = "card", accent = "blue",
          headline = "Cards", lines = listOf("Pinch to scan", "Swipe, pinch → ${mode.next().label}"))
      GlassesMode.ITEMS -> HudDisplay(layout = "title", kicker = "DEALS", icon = "tag", accent = "green",
          headline = "Deals", lines = listOf("Pinch to price one", "Swipe: Shelf, ${mode.next().label}"))
      GlassesMode.CHAT -> HudDisplay(layout = "title", kicker = "CLAUDE", icon = "brain", accent = "teal",
          headline = "Claude", lines = listOf("Pinch to talk", "Swipe: Photo, ${mode.next().label}"))
    }
  }

  /** After "Hey Meta, start CardScout": the photo is already taken, ask about it (answered by the Spark). */
  val LAUNCH: HudDisplay =
      HudDisplay(layout = "title", kicker = "SCOUT", icon = "mic", accent = "violet", headline = "Cards · Deals",
          lines = listOf("Claude, or ask"))

  val IDLE: HudDisplay =
      message("CardScout ready", "Pinch or press capture", "to scan a card.", footer = "Hold capture: voice")

  /** Greedy word wrap, used for long error strings. */
  fun wrap(text: String, width: Int): List<String> {
    val out = mutableListOf<String>()
    var line = StringBuilder()
    for (word in text.split(Regex("\\s+")).filter { it.isNotEmpty() }) {
      if (line.isNotEmpty() && line.length + 1 + word.length > width) {
        out += line.toString()
        line = StringBuilder()
      }
      if (line.isNotEmpty()) line.append(' ')
      line.append(word)
    }
    if (line.isNotEmpty()) out += line.toString()
    return out
  }
}

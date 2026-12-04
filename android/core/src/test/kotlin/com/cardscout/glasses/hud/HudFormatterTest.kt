package com.cardscout.glasses.hud

import com.cardscout.glasses.model.GlassesMode
import com.cardscout.glasses.model.HudDisplay
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class HudFormatterTest {
  @Test
  fun `caps lines and truncates with ellipsis`() {
    val d = HudFormatter.normalize(HudDisplay(headline = "x".repeat(40), lines = List(8) { "y".repeat(50) }, verdict = "negotiate"))
    assertEquals(HudFormatter.MAX_LINES, d.lines.size)
    assertEquals(HudFormatter.MAX_HEADLINE_CHARS, d.headline.length)
    assertTrue(d.lines.all { it.length == HudFormatter.MAX_LINE_CHARS && it.endsWith("…") })
    assertEquals("NEGOTIATE", d.verdict)
  }

  @Test
  fun `blank optional fields become null and accent is canonical`() {
    val d = HudFormatter.normalize(HudDisplay(headline = " ", subhead = "  ", footer = "", lines = listOf("", " a  b "), accent = "GREEN"))
    assertEquals("CardScout", d.headline)
    assertNull(d.subhead)
    assertNull(d.footer)
    assertEquals(listOf("a b"), d.lines)
    assertEquals("green", d.accent)
  }

  @Test
  fun `errors stay glanceable`() {
    // a long technical detail is for the phone log; the glasses get the title and a short next step
    val d = HudFormatter.error("Scan failed", "The backend at 192.168.1.50 did not answer within the configured timeout window")
    assertEquals("error", d.layout)
    assertEquals(listOf("Pinch to try again"), d.lines)
    assertEquals(listOf("Grant mic access"), HudFormatter.error("Mic blocked", "Grant mic access").lines)
  }

  @Test
  fun `progress cards are one word with no buttons needed`() {
    val p = HudFormatter.progress("Pricing", icon = "tag", accent = "green")
    assertEquals("progress", p.layout)
    assertEquals("Pricing", p.headline)
    assertTrue(p.lines.isEmpty())
  }

  @Test
  fun `list rows keep their value column`() {
    val d = HudFormatter.normalize(HudDisplay(layout = "list", kicker = "3 WORTH A LOOK", headline = "Best", lines = listOf("Le Creuset\t+$135")))
    assertEquals("Le Creuset\t+$135", d.lines.single())
  }

  @Test
  fun `wrap keeps words intact`() {
    assertEquals(listOf("one two", "three"), HudFormatter.wrap("one two three", 8))
  }

  @Test
  fun `three modes cycle and each has a home card`() {
    assertEquals(listOf("Everyday", "Cards", "Deals", "Claude"), GlassesMode.entries.map { it.label })
    assertEquals(GlassesMode.LIFE, GlassesMode.CHAT.next())
    assertEquals(GlassesMode.CHAT, GlassesMode.LIFE.previous())
    assertEquals(GlassesMode.CARDS, GlassesMode.parse("deals"))  // saved/backends' name for the card mode
    assertEquals(GlassesMode.ITEMS, GlassesMode.parse("items"))
    assertEquals("deals", GlassesMode.ITEMS.voiceWire)
    val homes = GlassesMode.entries.map { HudFormatter.home(it) }
    assertEquals(listOf("Everyday", "Cards", "Deals", "Claude"), homes.map { it.headline })
    assertEquals(null, homes.last().footer)  // no page dots on home cards
    assertTrue(homes.all { it.lines.size <= 2 })
  }
}

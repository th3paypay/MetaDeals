package com.cardscout.glasses.api

import com.cardscout.glasses.model.Accent
import com.cardscout.glasses.model.CardScoutJson
import com.cardscout.glasses.hud.HudFormatter
import com.cardscout.glasses.model.HudDisplay
import com.cardscout.glasses.model.HudLayout
import com.cardscout.glasses.model.ScanResult
import com.cardscout.glasses.model.ScanStatus
import com.cardscout.glasses.model.Verdict
import com.cardscout.glasses.model.VoiceIntent
import com.cardscout.glasses.model.VoiceRequest
import com.cardscout.glasses.model.VoiceResponse
import kotlinx.serialization.builtins.ListSerializer
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

fun fixture(name: String): String =
    requireNotNull(ApiModelsParsingTest::class.java.getResourceAsStream("/fixtures/$name")) { "missing fixture $name" }
        .bufferedReader()
        .use { it.readText() }

class ApiModelsParsingTest {

  @Test
  fun `full scan result decodes every contract field`() {
    val scan = CardScoutJson.decodeFromString(ScanResult.serializer(), fixture("scan_result_full.json"))

    assertEquals("scn_01HZX", scan.id)
    assertEquals("ses_42", scan.sessionId)
    assertEquals(ScanStatus.COMPLETE, scan.statusValue)
    assertEquals("Charizard", scan.card?.name)
    assertEquals("Base Set", scan.card?.setName)
    assertEquals("4/102", scan.card?.number)
    assertEquals("base1-4", scan.card?.catalogId)
    assertEquals(0.93, scan.identification?.confidence!!, 1e-9)
    assertEquals(
        listOf("Charizard · Base Set 2 · 4/130", "Charizard (Legendary Collection)"),
        scan.identification?.alternativeLabels(),
    )
    assertEquals(2, scan.market?.sources?.size)
    assertTrue(scan.market!!.sources[0].isFixture)
    assertEquals(398.0, scan.market.sources[1].price!!, 1e-9)
    assertNull(scan.market.sources[1].updatedAt)
    assertEquals(405.0, scan.market.referencePriceUsd!!, 1e-9)
    assertFalse(scan.comps!!.available)
    assertEquals("eBay sold listings not configured", scan.comps.reason)
    assertEquals("6.5", scan.condition?.gradeEstimate) // numeric grade accepted as text
    assertEquals(2, scan.condition?.issues?.size)
    assertEquals(330.0, scan.offer?.maximum!!, 1e-9)
    assertEquals(Verdict.NEGOTIATE, scan.recommendation?.verdictValue)
    val display = scan.display!!
    assertEquals(HudLayout.SCAN_RESULT, display.layoutValue)
    assertEquals(Accent.AMBER, display.accentValue)
    assertEquals(4, display.lines.size)
    assertEquals("NEGOTIATE", display.verdict)
    assertTrue(scan.errors.isEmpty())
    assertEquals(5, scan.displayPages.size)
    assertEquals("3/5", scan.displayPages[2].footer)
    assertEquals(scan.displayPages, scan.hudPages)
  }

  @Test
  fun `hudPages falls back to the single display when display_pages is absent`() {
    val scan = CardScoutJson.decodeFromString(ScanResult.serializer(), """{"id":"x","display":{"headline":"Only"}}""")
    assertEquals(listOf("Only"), scan.hudPages.map { it.headline })
  }

  @Test
  fun `summary list tolerates missing fields, numeric card numbers and unknown verdicts`() {
    val list = CardScoutJson.decodeFromString(ListSerializer(ScanResult.serializer()), fixture("scan_list.json"))
    assertEquals(2, list.size)
    assertEquals("60", list[0].card?.number)
    assertEquals(Verdict.BUY, list[0].recommendation?.verdictValue)
    assertEquals(Accent.GREEN, list[0].display?.accentValue)
    assertEquals(ScanStatus.FAILED, list[1].statusValue)
    assertNull(list[1].card)
    assertNull(list[1].recommendation?.verdictValue) // "MAYBE_LATER" is unknown -> null, no crash
    assertEquals(listOf("No card detected"), list[1].errors)
  }

  @Test
  fun `voice response decodes intent and price`() {
    val voice = CardScoutJson.decodeFromString(VoiceResponse.serializer(), fixture("voice_response.json"))
    assertEquals(VoiceIntent.SET_ASKING_PRICE, voice.intentValue)
    assertEquals(25.0, voice.askingPrice!!, 1e-9)
    assertEquals("Asking $25", voice.display?.headline)
    assertNull(voice.scan)
  }

  @Test
  fun `everyday cards keep whole bullets and parse kicker and icon`() {
    val json = """{"layout":"step","headline":"Step 2","subhead":"Patch a flat bike tire","lines":["Remove the tire from the rim with tire levers, then find the puncture by pumping air in."],"verdict":null,"accent":"violet","footer":"2/5","kicker":"STEPS · SPARK","icon":"list"}"""
    val d = HudFormatter.normalize(CardScoutJson.decodeFromString(HudDisplay.serializer(), json))
    assertEquals(HudLayout.STEP, d.layoutValue)
    assertEquals(Accent.VIOLET, d.accentValue)
    assertEquals("STEPS · SPARK", d.kicker)
    assertEquals("list", d.icon)
    assertEquals(88, d.lines.single().length)  // not cut to 34 like deal cards
  }

  @Test
  fun `captions card keeps an empty headline and parses`() {
    val json = """{"stream_id":"s1","language":"es","partial":"y luego","display":{"layout":"captions","headline":"","lines":["Where is the bathroom?","and then …"],"accent":"teal","kicker":"CAPTIONS · ES→EN","icon":"captions","footer":"double pinch to stop"},"committed":[],"lines":[]}"""
    val r = CardScoutJson.decodeFromString(com.cardscout.glasses.model.CaptionResponse.serializer(), json)
    val hud = HudFormatter.normalize(r.display!!)
    assertEquals("s1", r.streamId)
    assertEquals(HudLayout.CAPTIONS, hud.layoutValue)
    assertEquals("", hud.headline)
    assertEquals(2, hud.lines.size)
  }

  @Test
  fun `unknown enum strings fall back safely`() {
    assertEquals(VoiceIntent.UNKNOWN, VoiceIntent.parse("dance"))
    assertEquals(Accent.BLUE, Accent.parse("purple"))
    assertEquals(HudLayout.MESSAGE, HudLayout.parse(null))
    assertEquals(ScanStatus.NEEDS_REVIEW, ScanStatus.parse("needs_review"))
    assertEquals(VoiceIntent.NEXT_PAGE, VoiceIntent.parse("next_page"))
  }

  @Test
  fun `voice request encodes snake_case keys and explicit nulls`() {
    val json = CardScoutJson.encodeToString(VoiceRequest.serializer(), VoiceRequest("price is 40", "ses_1", null))
    assertEquals("""{"text":"price is 40","session_id":"ses_1","scan_id":null,"mode":"deals"}""", json)
  }

  @Test
  fun `display with null accent and missing lines uses defaults`() {
    val scan = CardScoutJson.decodeFromString(ScanResult.serializer(), """{"id":"x","display":{"headline":"Hi","accent":null}}""")
    assertEquals("blue", scan.display?.accent)
    assertTrue(scan.display!!.lines.isEmpty())
  }
}

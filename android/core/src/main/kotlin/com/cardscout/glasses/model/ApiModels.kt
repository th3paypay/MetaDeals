package com.cardscout.glasses.model

import kotlinx.serialization.KSerializer
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.descriptors.PrimitiveKind
import kotlinx.serialization.descriptors.PrimitiveSerialDescriptor
import kotlinx.serialization.descriptors.SerialDescriptor
import kotlinx.serialization.encoding.Decoder
import kotlinx.serialization.encoding.Encoder
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonDecoder
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonPrimitive

/**
 * Kotlin mirror of the backend API contract (see HARDWARE_SETUP.md / task spec).
 *
 * Decoding is deliberately lenient: every field has a default so partial "summary" objects from
 * `GET /api/v1/scans` and future backend additions decode without errors. Enumerated string
 * fields (status, verdict, accent, layout, intent) are kept as raw strings with typed accessors,
 * so a new backend value never breaks parsing.
 */
val CardScoutJson: Json = Json {
  ignoreUnknownKeys = true
  coerceInputValues = true
  explicitNulls = true
  encodeDefaults = true
  isLenient = true
}

enum class Accent { GREEN, AMBER, RED, BLUE, VIOLET, TEAL;
  companion object {
    fun parse(raw: String?): Accent =
        entries.firstOrNull { it.name.equals(raw?.trim(), ignoreCase = true) } ?: BLUE
  }
}

enum class Verdict { BUY, NEGOTIATE, PASS, UNSURE;
  companion object {
    fun parse(raw: String?): Verdict? =
        entries.firstOrNull { it.name.equals(raw?.trim(), ignoreCase = true) }
  }
}

enum class HudLayout { SCAN_RESULT, MESSAGE, ERROR, STEP, CAPTIONS, PROGRESS, LIST, CONFIRM, TITLE;
  companion object {
    fun parse(raw: String?): HudLayout =
        entries.firstOrNull { it.name.equals(raw?.trim(), ignoreCase = true) } ?: MESSAGE
  }
}

enum class ScanStatus { COMPLETE, FAILED, NEEDS_REVIEW, UNKNOWN;
  companion object {
    fun parse(raw: String?): ScanStatus =
        entries.firstOrNull { it.name.equals(raw?.trim(), ignoreCase = true) } ?: UNKNOWN
  }
}

enum class VoiceIntent { SCAN, SET_ASKING_PRICE, HISTORY, REPEAT, HELP, NEXT_PAGE, UNKNOWN;
  companion object {
    fun parse(raw: String?): VoiceIntent =
        entries.firstOrNull { it.name.equals(raw?.trim(), ignoreCase = true) } ?: UNKNOWN
  }
}

/** The 600x600 monocular HUD payload. Field names follow the contract's `Display` object. */
@Serializable
data class HudDisplay(
    val layout: String = "message",
    val headline: String = "",
    val subhead: String? = null,
    val lines: List<String> = emptyList(),
    val verdict: String? = null,
    val accent: String = "blue",
    val footer: String? = null,
    /** Small label above the headline, e.g. "LOOK · SPARK" (everyday mode). */
    val kicker: String? = null,
    /** Skill glyph: eye, text, globe, spark, list, calc, leaf, bookmark, shield. */
    val icon: String? = null,
    /** Glance cards: the one big number (a price, a total). */
    val hero: String? = null,
    /** Glance cards: a contextual button to offer ("price" = price it, "list" = list it on eBay). */
    val action: String? = null,
) {
  val accentValue: Accent get() = Accent.parse(accent)
  val layoutValue: HudLayout get() = HudLayout.parse(layout)
}

@Serializable
data class CardInfo(
    val name: String? = null,
    @SerialName("set_name") val setName: String? = null,
    @Serializable(with = LenientStringSerializer::class) val number: String? = null,
    val rarity: String? = null,
    val variant: String? = null,
    @Serializable(with = LenientStringSerializer::class)
    @SerialName("catalog_id")
    val catalogId: String? = null,
    @SerialName("image_url") val imageUrl: String? = null,
)

@Serializable
data class Identification(
    val confidence: Double? = null,
    val method: String? = null,
    /** Contract leaves the element type open ("[...]"); kept as raw JSON. */
    val alternatives: List<JsonElement> = emptyList(),
) {
  /** Best-effort human label for each alternative (object with `name`, or a plain string). */
  fun alternativeLabels(): List<String> =
      alternatives.mapNotNull { element ->
        when (element) {
          is JsonPrimitive -> element.contentOrNull
          is JsonObject ->
              listOfNotNull(
                      (element["name"] as? JsonPrimitive)?.contentOrNull,
                      (element["set_name"] as? JsonPrimitive)?.contentOrNull,
                      (element["number"] as? JsonPrimitive)?.contentOrNull,
                  )
                  .joinToString(" · ")
                  .ifBlank { element.toString() }
          else -> null
        }
      }
}

@Serializable
data class MarketSource(
    val source: String? = null,
    val currency: String? = null,
    val price: Double? = null,
    @SerialName("price_type") val priceType: String? = null,
    @SerialName("updated_at") val updatedAt: String? = null,
    val url: String? = null,
    @SerialName("is_fixture") val isFixture: Boolean = false,
)

@Serializable
data class Market(
    val sources: List<MarketSource> = emptyList(),
    @SerialName("reference_price_usd") val referencePriceUsd: Double? = null,
)

@Serializable
data class CompItem(
    val title: String? = null,
    val price: Double? = null,
    val currency: String? = null,
    @SerialName("sold_at") val soldAt: String? = null,
    val url: String? = null,
    val source: String? = null,
)

@Serializable
data class Comps(
    val available: Boolean = false,
    val reason: String? = null,
    val items: List<CompItem> = emptyList(),
)

@Serializable
data class Condition(
    @Serializable(with = LenientStringSerializer::class)
    @SerialName("grade_estimate")
    val gradeEstimate: String? = null,
    val confidence: Double? = null,
    val issues: List<String> = emptyList(),
    val notes: String? = null,
)

@Serializable
data class Offer(
    val opening: Double? = null,
    val target: Double? = null,
    val maximum: Double? = null,
    val currency: String? = "USD",
    val basis: String? = null,
)

@Serializable
data class Recommendation(
    val verdict: String? = null,
    val summary: String? = null,
) {
  val verdictValue: Verdict? get() = Verdict.parse(verdict)
}

@Serializable
data class ScanResult(
    val id: String = "",
    @SerialName("created_at") val createdAt: String? = null,
    @SerialName("session_id") val sessionId: String? = null,
    val status: String? = null,
    val card: CardInfo? = null,
    val identification: Identification? = null,
    val market: Market? = null,
    val comps: Comps? = null,
    val condition: Condition? = null,
    val offer: Offer? = null,
    val recommendation: Recommendation? = null,
    val display: HudDisplay? = null,
    /** Paged HUD views (result, recommendation, prices, condition, comps; footer like "1/5"). */
    @SerialName("display_pages") val displayPages: List<HudDisplay> = emptyList(),
    @SerialName("glance_pages") val glancePages: List<HudDisplay> = emptyList(),
    /** The verdict in one sentence, read aloud on the glasses. */
    val spoken: String? = null,
    val errors: List<String> = emptyList(),
) {
  val statusValue: ScanStatus get() = ScanStatus.parse(status)

  /** Pages to show on the HUD: `display_pages` if present, else the single `display`. */
  val hudPages: List<HudDisplay> get() = displayPages.ifEmpty { listOfNotNull(display) }

  /** What the glasses show: the backend's glance version when present (big, one idea per card). */
  val glassesPages: List<HudDisplay> get() = glancePages.ifEmpty { hudPages }
}

@Serializable
data class SessionInfo(
    val id: String = "",
    val label: String? = null,
    @SerialName("created_at") val createdAt: String? = null,
)

@Serializable
data class CreateSessionRequest(val label: String?)

@Serializable
data class VoiceRequest(
    val text: String,
    @SerialName("session_id") val sessionId: String?,
    @SerialName("scan_id") val scanId: String?,
    /** "life" (everyday) or "deals" (cards and items); decides what "what's this?" means. */
    val mode: String = GlassesMode.CARDS.voiceWire,
)

/**
 * Three modes, side by side like Meta's home tabs: Everyday (Scout), Cards (Pokémon cards, eBay) and Deals (thrift
 * finds: any non-card item priced from eBay comps). [wire] is what's saved and what the backend's voice endpoint calls
 * the mode; Cards keeps "deals" there (its card/eBay voice commands), Deals items send "deals" too.
 */
enum class GlassesMode(val wire: String, val label: String) {
  LIFE("life", "Everyday"),
  CARDS("deals", "Cards"),
  ITEMS("items", "Deals"),
  CHAT("chat", "Claude");

  /** Mode name the backend's /voice understands ("life" or "deals"). */
  val voiceWire: String get() = if (this == LIFE) "life" else "deals"

  fun next(): GlassesMode = entries[(ordinal + 1) % entries.size]

  fun previous(): GlassesMode = entries[(ordinal + entries.size - 1) % entries.size]

  companion object {
    fun parse(raw: String?): GlassesMode? {
      val r = raw?.trim()?.lowercase() ?: return null
      return when (r) {
        "cards", "card" -> CARDS
        "thrift" -> ITEMS
        else -> entries.firstOrNull { it.wire == r }
      }
    }
  }
}

/**
 * Everyday-mode answer (`POST /api/v1/life`, `GET /api/v1/life/{id}`). When "price it" hands a photo to the deal
 * scanner the same endpoint returns a scan instead; [kind] is then "single", "item" or "multi".
 */
@Serializable
data class LifeAnswer(
    val id: String? = null,
    val kind: String? = null,
    val skill: String? = null,
    val pending: Boolean = false,
    val source: String? = null,
    val spoken: String? = null,
    val display: HudDisplay? = null,
    @SerialName("display_pages") val displayPages: List<HudDisplay> = emptyList(),
    @SerialName("glance_pages") val glancePages: List<HudDisplay> = emptyList(),
    /** Set on a "captions on" voice reply: language to translate the conversation into ("en", "es", ...). */
    @SerialName("translate_to") val translateTo: String? = null,
) {
  val pages: List<HudDisplay> get() = glancePages.ifEmpty { displayPages.ifEmpty { listOfNotNull(display) } }
}

/** `POST /api/v1/captions`: one ~1 s chunk of 16 kHz mono PCM16 (base64) for a live-captions stream. */
@Serializable
data class CaptionChunk(
    @SerialName("stream_id") val streamId: String?,
    val pcm16: String,
    @SerialName("translate_to") val translateTo: String?,
    val final: Boolean = false,
)

@Serializable
data class CaptionResponse(
    @SerialName("stream_id") val streamId: String,
    val language: String? = null,
    val partial: String? = null,
    val display: HudDisplay? = null,
    val error: String? = null,
    /** Lines finished in this chunk (a pause or the final chunk). */
    val committed: List<CaptionLine> = emptyList(),
)

@Serializable
data class CaptionLine(val text: String, val lang: String? = null, val translation: String? = null)

@Serializable
data class VoiceResponse(
    val intent: String? = null,
    @SerialName("asking_price") val askingPrice: Double? = null,
    val display: HudDisplay? = null,
    val scan: ScanResult? = null,
    @SerialName("display_pages") val displayPages: List<HudDisplay>? = null,
    @SerialName("glance_pages") val glancePages: List<HudDisplay>? = null,
    /** Text to speak through the glasses' speakers (everyday answers). */
    val reply: String? = null,
    val life: LifeAnswer? = null,
    /** Set when the user switched modes by voice ("deals mode", "switch"). */
    val mode: String? = null,
) {
  val intentValue: VoiceIntent get() = VoiceIntent.parse(intent)
}

/** `GET /api/v1/health` → `{"status":"ok", ...}`; extra keys are kept verbatim. */
data class HealthStatus(val status: String, val raw: JsonObject) {
  val isOk: Boolean get() = status.equals("ok", ignoreCase = true)
}

/** Accepts a JSON string *or* number (e.g. `"grade_estimate": 8.5`) and exposes it as text. */
object LenientStringSerializer : KSerializer<String> {
  override val descriptor: SerialDescriptor =
      PrimitiveSerialDescriptor("LenientString", PrimitiveKind.STRING)

  // JSON null is handled by the generated `.nullable` wrapper before this is called.
  override fun deserialize(decoder: Decoder): String {
    val jsonDecoder = decoder as? JsonDecoder ?: return decoder.decodeString()
    return when (val element = jsonDecoder.decodeJsonElement()) {
      is JsonPrimitive -> element.jsonPrimitive.contentOrNull ?: ""
      else -> element.toString()
    }
  }

  override fun serialize(encoder: Encoder, value: String) {
    encoder.encodeString(value)
  }
}

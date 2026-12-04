package com.cardscout.glasses.api

import com.cardscout.glasses.model.CaptionResponse
import com.cardscout.glasses.model.GlassesMode
import com.cardscout.glasses.model.HealthStatus
import com.cardscout.glasses.model.LifeAnswer
import com.cardscout.glasses.model.ScanResult
import com.cardscout.glasses.model.SessionInfo
import com.cardscout.glasses.model.VoiceResponse

/** Connection settings for the CardScout backend (stored in DataStore by the app). */
data class ApiConfig(val baseUrl: String, val deviceToken: String) {
  val isConfigured: Boolean get() = baseUrl.isNotBlank() && deviceToken.isNotBlank()
}

/** Where the scanned image came from; sent as the multipart `source` field. */
enum class ScanSource(val wireValue: String) {
  GLASSES("glasses"),
  PHONE("phone"),
  SIMULATOR("simulator"),
}

/** Optional `condition` form field for POST /api/v1/scans. */
enum class ConditionHint(val wireValue: String, val label: String) {
  NM("NM", "Near Mint"),
  LP("LP", "Lightly Played"),
  MP("MP", "Moderately Played"),
  HP("HP", "Heavily Played"),
  DMG("DMG", "Damaged"),
}

/** Optional `variant` form field for POST /api/v1/scans. */
enum class VariantHint(val wireValue: String, val label: String) {
  NORMAL("normal", "Normal"),
  HOLO("holo", "Holo"),
  REVERSE_HOLO("reverse_holo", "Reverse holo"),
}

class ScanUpload(
    val image: ByteArray,
    val mimeType: String = "image/jpeg",
    val fileName: String = "scan.jpg",
    val sessionId: String? = null,
    val askingPriceUsd: Double? = null,
    val voiceCommand: String? = null,
    val source: ScanSource,
    /** Free-text identification hint, e.g. "Charizard 4/102". */
    val hint: String? = null,
    val condition: ConditionHint? = null,
    val variant: VariantHint? = null,
)

sealed interface ApiResult<out T> {
  data class Success<T>(val value: T) : ApiResult<T>

  /** Non-2xx response. [message] is `detail` from a FastAPI-style error body when present. */
  data class HttpError(val code: Int, val message: String, val body: String?) : ApiResult<Nothing>

  data class NetworkError(val message: String, val cause: Throwable? = null) : ApiResult<Nothing>

  data class DecodeError(val message: String, val body: String?) : ApiResult<Nothing>

  data class NotConfigured(val message: String) : ApiResult<Nothing>
}

fun <T> ApiResult<T>.getOrNull(): T? = (this as? ApiResult.Success)?.value

fun ApiResult<*>.errorMessage(): String? =
    when (this) {
      is ApiResult.Success -> null
      is ApiResult.HttpError -> "HTTP $code: $message"
      is ApiResult.NetworkError -> "Network error: $message"
      is ApiResult.DecodeError -> "Bad response: $message"
      is ApiResult.NotConfigured -> message
    }

/** Client for the CardScout backend contract (`/api/v1/...`). */
interface CardScoutApi {
  suspend fun health(): ApiResult<HealthStatus>

  suspend fun createSession(label: String?): ApiResult<SessionInfo>

  suspend fun submitScan(upload: ScanUpload): ApiResult<ScanResult>

  suspend fun listScans(sessionId: String? = null, limit: Int? = null): ApiResult<List<ScanResult>>

  suspend fun getScan(id: String): ApiResult<ScanResult>

  /** GET /api/v1/scans/{id}/image → stored JPEG bytes. */
  suspend fun getScanImage(id: String): ApiResult<ByteArray>

  suspend fun voice(text: String, sessionId: String?, scanId: String?, mode: GlassesMode = GlassesMode.CARDS): ApiResult<VoiceResponse>

  /** POST /api/v1/life: ask Scout, optionally about a photo. */
  suspend fun life(text: String, image: ByteArray?, sessionId: String?): ApiResult<LifeAnswer>

  /** POST /api/v1/items/scan: a thrift find (any non-card item) identified and priced from eBay comps. */
  suspend fun itemScan(image: ByteArray, sessionId: String?): ApiResult<LifeAnswer>

  /** POST /api/v1/items/aisle: a whole shelf in one photo, every item priced, most valuable first. */
  suspend fun shelfScan(image: ByteArray, sessionId: String?): ApiResult<LifeAnswer>

  /** POST /api/v1/chat: one message in the ongoing Claude conversation (words and/or a photo); reply arrives pending. */
  suspend fun chat(text: String, image: ByteArray?): ApiResult<LifeAnswer>

  /** GET /api/v1/chat/{id}: poll a Claude reply until it is no longer pending. */
  suspend fun getChat(id: String): ApiResult<LifeAnswer>

  /** GET /api/v1/life/{id}: poll an answer while `pending` (Claude is still working). */
  suspend fun getLife(id: String): ApiResult<LifeAnswer>

  /** POST /api/v1/captions: send one audio chunk of a live-captions stream; returns the HUD card to show. */
  suspend fun captions(streamId: String?, pcm16: ByteArray, translateTo: String?, final: Boolean = false): ApiResult<CaptionResponse>

  suspend fun stopCaptions(streamId: String): ApiResult<Unit>
}

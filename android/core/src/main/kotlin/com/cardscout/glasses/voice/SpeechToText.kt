package com.cardscout.glasses.voice

import kotlinx.coroutines.delay

sealed interface SpeechResult {
  data class Text(val text: String) : SpeechResult

  data object NoMatch : SpeechResult

  data class Error(val message: String) : SpeechResult
}

/**
 * Speech → text. The app's real implementation wraps Android's SpeechRecognizer on the phone
 * (glasses mic reaches it over Bluetooth HFP when routed); the text is then sent to
 * POST /api/v1/voice.
 */
interface SpeechToText {
  val description: String

  suspend fun listenOnce(timeoutMs: Long = 8_000): SpeechResult
}

/** Scripted recognizer for the simulator and tests. */
class MockSpeechToText(
    scripted: List<String> = listOf("scan this card", "asking price twenty five dollars", "what's it worth"),
    private val latencyMs: Long = 800,
) : SpeechToText {
  override val description = "Simulated speech (scripted phrases)"
  private val phrases = ArrayDeque(scripted)

  /** Next result to return, overriding the script. */
  @Volatile var nextResult: SpeechResult? = null

  override suspend fun listenOnce(timeoutMs: Long): SpeechResult {
    delay(latencyMs.coerceAtMost(timeoutMs))
    nextResult?.let {
      nextResult = null
      return it
    }
    val phrase = synchronized(phrases) { phrases.removeFirstOrNull()?.also { phrases.addLast(it) } }
    return phrase?.let { SpeechResult.Text(it) } ?: SpeechResult.NoMatch
  }
}

package com.cardscout.glasses.voice

import android.content.Context
import android.content.Intent
import android.os.Bundle
import android.speech.RecognitionListener
import android.speech.RecognizerIntent
import android.speech.SpeechRecognizer
import kotlin.coroutines.resume
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull

/**
 * Phone-side speech recognition (android.speech.SpeechRecognizer). With real glasses the app first
 * routes input to the glasses mic over Bluetooth HFP (MetaAudioIO); whether the recognizer service
 * honours that route is UNVERIFIED and must be checked on hardware (docs/META_DAT_RESEARCH.md).
 */
class AndroidSpeechToText(private val context: Context) : SpeechToText {
  override val description = "Android SpeechRecognizer (phone)"

  val isAvailable: Boolean get() = SpeechRecognizer.isRecognitionAvailable(context)

  override suspend fun listenOnce(timeoutMs: Long): SpeechResult =
      withContext(Dispatchers.Main) {
        if (!isAvailable) return@withContext SpeechResult.Error("No speech recognition service on this phone")
        val recognizer = SpeechRecognizer.createSpeechRecognizer(context)
        try {
          withTimeoutOrNull(timeoutMs + 2_000) { listen(recognizer) } ?: SpeechResult.Error("Speech recognition timed out")
        } finally {
          recognizer.destroy()
        }
      }

  private suspend fun listen(recognizer: SpeechRecognizer): SpeechResult = suspendCancellableCoroutine { cont ->
    recognizer.setRecognitionListener(
        object : RecognitionListener {
          override fun onResults(results: Bundle?) {
            val text = results?.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)?.firstOrNull()
            if (cont.isActive) cont.resume(if (text.isNullOrBlank()) SpeechResult.NoMatch else SpeechResult.Text(text))
          }

          override fun onError(error: Int) {
            val result =
                when (error) {
                  SpeechRecognizer.ERROR_NO_MATCH, SpeechRecognizer.ERROR_SPEECH_TIMEOUT -> SpeechResult.NoMatch
                  SpeechRecognizer.ERROR_INSUFFICIENT_PERMISSIONS -> SpeechResult.Error("Microphone permission missing")
                  SpeechRecognizer.ERROR_NETWORK, SpeechRecognizer.ERROR_NETWORK_TIMEOUT -> SpeechResult.Error("Speech service network error")
                  SpeechRecognizer.ERROR_RECOGNIZER_BUSY -> SpeechResult.Error("Recognizer busy")
                  else -> SpeechResult.Error("Speech recognizer error $error")
                }
            if (cont.isActive) cont.resume(result)
          }

          override fun onReadyForSpeech(params: Bundle?) = Unit
          override fun onBeginningOfSpeech() = Unit
          override fun onRmsChanged(rmsdB: Float) = Unit
          override fun onBufferReceived(buffer: ByteArray?) = Unit
          override fun onEndOfSpeech() = Unit
          override fun onPartialResults(partialResults: Bundle?) = Unit
          override fun onEvent(eventType: Int, params: Bundle?) = Unit
        },
    )
    val intent =
        Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH).apply {
          putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
          putExtra(RecognizerIntent.EXTRA_MAX_RESULTS, 1)
          putExtra(RecognizerIntent.EXTRA_PARTIAL_RESULTS, false)
        }
    recognizer.startListening(intent)
    cont.invokeOnCancellation { runCatching { recognizer.cancel() } }
  }
}

package com.cardscout.glasses.voice

import android.content.Context
import android.speech.tts.TextToSpeech
import java.util.Locale

/**
 * Speaks Scout's answers with Android TextToSpeech. With the glasses connected as the phone's Bluetooth audio device
 * the speech plays through their open-ear speakers. NOT TESTED ON HARDWARE: whether the audio routes to the glasses
 * while the mic is on HFP.
 */
class Speaker(context: Context) {
  private var ready = false
  private var pending: String? = null
  private val tts: TextToSpeech =
      TextToSpeech(context.applicationContext) { status ->
        ready = status == TextToSpeech.SUCCESS
        if (ready) {
          tts.language = Locale.US
          tts.setSpeechRate(1.05f)
          pending?.let { say(it) }
          pending = null
        }
      }

  private var onDone: (() -> Unit)? = null

  init {
    tts.setOnUtteranceProgressListener(object : android.speech.tts.UtteranceProgressListener() {
      override fun onStart(id: String?) {}
      override fun onDone(id: String?) = finish()
      @Deprecated("Deprecated in Java") override fun onError(id: String?) = finish()
      override fun onStop(id: String?, interrupted: Boolean) = finish()
    })
  }

  private fun finish() {
    val f = onDone
    onDone = null
    f?.invoke()
  }

  /**
   * [call] = play on the voice-call stream (USAGE_VOICE_COMMUNICATION), which follows the communication device the
   * caller routed to the glasses (HFP); otherwise the media stream, which goes wherever media audio goes (A2DP).
   * [done] runs once the speech has finished (or was stopped).
   */
  fun say(text: String, call: Boolean = false, done: (() -> Unit)? = null) {
    if (!ready) {
      pending = text
      done?.invoke()
      return
    }
    finish()
    onDone = done
    tts.setAudioAttributes(
        android.media.AudioAttributes.Builder()
            .setUsage(if (call) android.media.AudioAttributes.USAGE_VOICE_COMMUNICATION else android.media.AudioAttributes.USAGE_ASSISTANT)
            .setContentType(android.media.AudioAttributes.CONTENT_TYPE_SPEECH)
            .build())
    tts.speak(text, TextToSpeech.QUEUE_FLUSH, null, "scout")
  }

  fun stop() {
    pending = null
    if (ready) tts.stop()
  }
}

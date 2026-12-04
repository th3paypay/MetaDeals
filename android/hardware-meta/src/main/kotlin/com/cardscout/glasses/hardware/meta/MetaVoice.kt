package com.cardscout.glasses.hardware.meta

import android.content.Intent
import android.util.Log
import com.meta.wearable.dat.core.Wearables
import com.meta.wearable.dat.core.selectors.AutoDeviceSelector
import com.meta.wearable.dat.core.voiceinvocations.VoiceInvocationsStream
import com.meta.wearable.dat.core.voiceinvocations.isVoiceInvocationsIntent
import com.meta.wearable.dat.core.voiceinvocations.startVoiceInvocationsStream
import com.meta.wearable.dat.core.voiceinvocations.types.actions.LaunchApp
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.launch

/**
 * "Hey Meta, start CardScout" (plugins/mwdat-android/skills/voice-invocations): one app-scoped stream, started after
 * Wearables.initialize. Every LaunchApp is answered exactly once. The spoken name is set in Wearables Developer Center.
 */
object MetaVoice {
  private var stream: VoiceInvocationsStream? = null

  fun isLaunchIntent(intent: Intent?): Boolean = intent != null && isVoiceInvocationsIntent(intent)

  fun start(scope: CoroutineScope, onLaunch: () -> Unit) {
    if (stream != null) return
    val s = Wearables.startVoiceInvocationsStream(AutoDeviceSelector())
    stream = s
    scope.launch {
      s.invocations.collect { inv ->
        if (inv is LaunchApp) {
          Log.i(TAG, "voice invocation: launch")
          onLaunch()
          inv.responseHandle.sendSuccess(actionOutput = null)
        }
      }
    }
    scope.launch { s.errors.collect { Log.w(TAG, "voice invocation error: $it") } }
    scope.launch { s.state.collect { Log.i(TAG, "voice invocations: $it") } }
  }
}

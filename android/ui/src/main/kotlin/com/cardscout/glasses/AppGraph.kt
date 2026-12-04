package com.cardscout.glasses

import android.app.Application
import android.util.Log
import com.cardscout.glasses.api.ApiConfig
import com.cardscout.glasses.api.CardScoutApi
import com.cardscout.glasses.api.OkHttpCardScoutApi
import com.cardscout.glasses.data.SettingsRepository
import com.cardscout.glasses.hardware.GlassesDevice
import com.cardscout.glasses.hardware.HardwareBackend
import com.cardscout.glasses.hardware.mock.MockGlassesFactory
import com.cardscout.glasses.hardware.mock.MockGlassesWorld
import com.cardscout.glasses.voice.AndroidSpeechToText
import com.cardscout.glasses.voice.MockSpeechToText
import com.cardscout.glasses.voice.SpeechToText
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.launch

/** Process-wide object graph (manual DI). */
class AppGraph(val app: Application, val hooks: FlavorHooks) {
  val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)

  /** "Hey Meta, start CardScout" (meta flavor voice invocations, or the launch intent it sends). */
  val voiceLaunches = kotlinx.coroutines.flow.MutableSharedFlow<Unit>(replay = 1, extraBufferCapacity = 1)

  /** "Open on the glasses" from the phone's quick-settings tile (until voice launch works). */
  val connectRequests = kotlinx.coroutines.flow.MutableSharedFlow<Unit>(replay = 1, extraBufferCapacity = 1)

  val settings = SettingsRepository(app, hooks.defaultBaseUrl, hooks.defaultUseRealGlasses)

  val api: CardScoutApi =
      OkHttpCardScoutApi(configProvider = { settings.current().let { ApiConfig(it.baseUrl, it.deviceToken) } })

  /** The simulated glasses persist across backend toggles so fault settings survive. */
  val mockWorld = MockGlassesWorld(scope)
  private val mockDevice: GlassesDevice = MockGlassesFactory.create(mockWorld)
  private var metaDevice: GlassesDevice? = null

  private val _glasses = MutableStateFlow(mockDevice)
  val glasses: StateFlow<GlassesDevice> = _glasses.asStateFlow()

  val mockSpeech = MockSpeechToText()
  val phoneSpeech = AndroidSpeechToText(app)

  init {
    scope.launch {
      settings.settings.map { it.useRealGlasses && hooks.metaAvailable }.distinctUntilChanged().collect { useMeta ->
        selectBackend(if (useMeta) HardwareBackend.META else HardwareBackend.MOCK)
      }
    }
  }

  private fun selectBackend(backend: HardwareBackend) {
    val current = _glasses.value
    if (current.backend == backend) return
    current.close()
    _glasses.value =
        when (backend) {
          HardwareBackend.MOCK -> mockDevice
          HardwareBackend.META ->
              metaDevice
                  ?: hooks.createMetaDevice(app, scope)?.also { metaDevice = it }
                  ?: run {
                    Log.w("CardScout", "Meta backend requested but this flavor has no DAT SDK; staying on mock")
                    mockDevice
                  }
        }
  }

  suspend fun speechFor(device: GlassesDevice): SpeechToText =
      if (device.backend == HardwareBackend.MOCK && !settings.current().usePhoneSpeechWithSimulator) mockSpeech else phoneSpeech
}

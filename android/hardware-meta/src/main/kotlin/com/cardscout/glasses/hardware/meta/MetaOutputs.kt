package com.cardscout.glasses.hardware.meta

import android.graphics.Bitmap
import android.Manifest
import android.annotation.SuppressLint
import android.content.Context
import android.content.pm.PackageManager
import android.media.AudioDeviceInfo
import android.media.AudioFormat
import android.media.AudioManager
import android.media.AudioRecord
import android.media.MediaRecorder
import com.cardscout.glasses.hardware.AudioIO
import com.cardscout.glasses.hardware.AudioLevel
import com.cardscout.glasses.hardware.AudioRoute
import com.cardscout.glasses.hardware.CapabilitySupport
import com.cardscout.glasses.hardware.CapturePress
import com.cardscout.glasses.hardware.DisplayRenderer
import com.cardscout.glasses.hardware.DragPhase
import com.cardscout.glasses.hardware.GlassesDevice
import com.cardscout.glasses.hardware.GlassesInputEvent
import com.cardscout.glasses.hardware.HardwareBackend
import com.cardscout.glasses.hardware.HardwareError
import com.cardscout.glasses.hardware.HudButton
import com.meta.wearable.dat.display.views.ActionRole
import com.meta.wearable.dat.display.views.ButtonStyle
import com.cardscout.glasses.hardware.HwResult
import com.cardscout.glasses.hardware.InputOrigin
import com.cardscout.glasses.hardware.InputPhase
import com.cardscout.glasses.hardware.NavDir
import com.cardscout.glasses.hardware.NeuralBandInput
import com.cardscout.glasses.hud.HudFormatter
import com.cardscout.glasses.model.Accent
import com.cardscout.glasses.model.HudDisplay
import com.cardscout.glasses.model.HudLayout
import com.meta.wearable.dat.display.views.Alignment
import com.meta.wearable.dat.display.views.Direction
import com.meta.wearable.dat.display.views.FlexBoxBackground
import com.meta.wearable.dat.display.views.IconName
import com.meta.wearable.dat.display.views.IconStyle
import com.meta.wearable.dat.display.views.ImageSize
import com.meta.wearable.dat.display.views.TextColor
import com.meta.wearable.dat.display.views.TextStyle
import com.meta.wearable.dat.inputs.types.ButtonType
import com.meta.wearable.dat.inputs.types.CapturePressType
import com.meta.wearable.dat.inputs.types.DragAction
import com.meta.wearable.dat.inputs.types.InputEvent
import com.meta.wearable.dat.inputs.types.InputSource
import com.meta.wearable.dat.inputs.types.InputsConfiguration
import com.meta.wearable.dat.inputs.types.InputsState
import com.meta.wearable.dat.inputs.types.NavDirection
import kotlin.math.abs
import kotlin.math.log10
import kotlin.math.sqrt
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asSharedFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.first
import android.util.Log
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.takeWhile
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull

// =================================================================================================
// Audio (Android platform APIs, not DAT)
// =================================================================================================

/**
 * Glasses microphone over Bluetooth HFP, exactly as Meta documents for Android:
 * docs `microphones-and-speakers` → "HFP (bidirectional) — Capture audio from the glasses
 * microphone": find `availableCommunicationDevices` of type TYPE_BLUETOOTH_SCO, set
 * `MODE_IN_COMMUNICATION`, `setCommunicationDevice(device)`.
 *
 * These are Android SDK APIs (no DAT call). NOT TESTED ON HARDWARE. Open questions:
 *  - we cannot be sure the SCO device is the glasses (vs. another headset); we report its
 *    productName and guess `isGlasses` from it.
 *  - whether Android's SpeechRecognizer service records from this route (see research doc).
 * Alternative TODO: DAT in-stream PCM (`StreamConfiguration(audioCodec = AudioCodec.PCM(...))`,
 *  experimental; skills/audio-streaming) which avoids HFP entirely.
 */
class MetaAudioIO(private val context: Context, private val holder: MetaSessionHolder) : AudioIO {
  override val support = CapabilitySupport.PLATFORM_API
  private val audioManager: AudioManager = context.getSystemService(AudioManager::class.java)

  private fun scoDevice(): AudioDeviceInfo? =
      audioManager.availableCommunicationDevices.firstOrNull { it.type == AudioDeviceInfo.TYPE_BLUETOOTH_SCO }

  private fun AudioDeviceInfo.toRoute(): AudioRoute {
    val name = productName?.toString().orEmpty()
    val looksLikeGlasses = Regex("(?i)(meta|ray-?ban|oakley)").containsMatchIn(name)
    return AudioRoute("${name.ifBlank { "Bluetooth headset" }} (Bluetooth SCO/HFP)", isGlasses = looksLikeGlasses)
  }

  override suspend fun routeInputToGlasses(): HwResult<AudioRoute> =
      withContext(Dispatchers.Main) {
        val device = scoDevice()
            ?: return@withContext HwResult.Err(
                HardwareError.NotConnected(capability, "No Bluetooth SCO (HFP) device — are the glasses paired to this phone for calls/audio?"))
        audioManager.mode = AudioManager.MODE_IN_COMMUNICATION
        if (!audioManager.setCommunicationDevice(device)) {
          return@withContext HwResult.Err(HardwareError.DeviceFailure(capability, "setCommunicationDevice() returned false"))
        }
        HwResult.Ok(device.toRoute())
      }

  override suspend fun releaseRoute() {
    withContext(Dispatchers.Main) {
      audioManager.clearCommunicationDevice()
      audioManager.mode = AudioManager.MODE_NORMAL
    }
  }

  override suspend fun openGlassesMic(): HwResult<kotlinx.coroutines.flow.Flow<ShortArray>> {
    val cam = when (val r = holder.ensureCamera(capability, withAudio = true)) {
      is HwResult.Ok -> r.value
      is HwResult.Err -> return r
    }
    val stream = cam.stream
    if (stream.state.value != com.meta.wearable.dat.camera.types.StreamState.STREAMING) {
      // collectors must be attached before start(); the returned Flow is cold, so frames are only read while collected
      stream.start().errorOrNull()?.let { return HwResult.Err(HardwareError.DeviceFailure(capability, "audio stream start: ${it.description}")) }
      withTimeoutOrNull(15_000) { stream.state.first { it == com.meta.wearable.dat.camera.types.StreamState.STREAMING } }
          ?: return HwResult.Err(HardwareError.Timeout(capability, "Glasses audio stream did not start"))
    }
    val pcm = stream.audioStream.map { frame ->
      val b = frame.buffer.duplicate().order(java.nio.ByteOrder.LITTLE_ENDIAN)
      b.rewind()
      val out = ShortArray(b.remaining() / 2)
      b.asShortBuffer().get(out)
      out
    }
    return HwResult.Ok(pcm)
  }

  override suspend fun closeGlassesMic() {
    holder.releaseCamera()  // the next photo re-adds the camera with its normal (video-only) configuration
  }

  @SuppressLint("MissingPermission") // checked explicitly below
  override suspend fun measureInputLevel(durationMs: Long): HwResult<AudioLevel> {
    if (context.checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
      return HwResult.Err(HardwareError.PermissionDenied(capability, "Android RECORD_AUDIO permission not granted"))
    }
    val route = when (val r = routeInputToGlasses()) {
      is HwResult.Ok -> r.value
      is HwResult.Err -> return r
    }
    delay(1_000) // let the SCO route settle (Meta's iOS guidance waits ~2s; Android not specified)
    return withContext(Dispatchers.IO) {
      val sampleRate = 16_000
      val minBuf = AudioRecord.getMinBufferSize(sampleRate, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT)
      val record =
          AudioRecord(MediaRecorder.AudioSource.VOICE_COMMUNICATION, sampleRate, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT, minBuf * 4)
      try {
        scoDevice()?.let { record.setPreferredDevice(it) }
        record.startRecording()
        val buf = ShortArray(minBuf)
        val total = (sampleRate * durationMs / 1000).toInt()
        var read = 0
        var sumSq = 0.0
        var peak = 0.0
        while (read < total && isActive) {
          val n = record.read(buf, 0, minOf(buf.size, total - read))
          if (n <= 0) break
          for (i in 0 until n) {
            val s = buf[i] / 32768.0
            sumSq += s * s
            peak = maxOf(peak, abs(s))
          }
          read += n
        }
        val actualRoute = record.routedDevice?.let { AudioRoute("${it.productName} (type ${it.type})", route.isGlasses && it.type == AudioDeviceInfo.TYPE_BLUETOOTH_SCO) } ?: route
        if (read == 0) return@withContext HwResult.Err(HardwareError.DeviceFailure(capability, "AudioRecord returned no samples"))
        val rms = sqrt(sumSq / read)
        HwResult.Ok(AudioLevel(20 * log10(rms.coerceAtLeast(1e-9)), peak, actualRoute, sampleRate, read * 1000L / sampleRate))
      } finally {
        runCatching { record.stop() }
        record.release()
      }
    }
  }
}

// =================================================================================================
// Display (Meta Ray-Ban Display)
// =================================================================================================

/**
 * Renders our [HudDisplay] JSON with the DAT display DSL.
 * Verified: `display.sendContent { flexBox(...) { text(...); icon(...) } }`, `display.clearDisplay()`,
 * TextStyle {HEADING, BODY, META}, TextColor {PRIMARY, SECONDARY}, FlexBoxBackground {NONE, CARD},
 * IconName entries used below — samples/DisplayAccess/.../display/DisplayViewModel.kt,
 * skills/display-access "Send display UI", javap FlexBoxScope / IconName.
 *
 * LIMITATION: the SDK has no arbitrary text/background colour, so the green/amber/red/blue accent
 * is conveyed with an icon instead of colour. NOT TESTED ON HARDWARE.
 */
/** Backend skill glyph names -> Meta system icons (names verified against mwdat-display 1.1.0 IconName). */
private val SKILL_ICONS: Map<String?, IconName> = mapOf(
    "eye" to IconName.FOUR_CORNER_FRAME,
    "text" to IconName.THREE_HORIZONTAL_LINES,
    "globe" to IconName.GLOBE_WESTERN_HEMISPHERE,
    "spark" to IconName.STAR_CIRCLE_TRIANGLE_AI,
    "list" to IconName.TRIANGLE_RIGHT_VERTICAL_LINE,
    "calc" to IconName.HASHTAG,
    "leaf" to IconName.FORK_KNIFE,
    "bookmark" to IconName.LIGHT_BULB,
    "shield" to IconName.PADLOCK_CLOSED,
    "tag" to IconName.SHOPPING_BAG,
    "captions" to IconName.SPEECH_BUBBLE,
)

/**
 * Draw the card's buttons as big tappable image tiles instead of DAT's fixed-size native buttons. OFF for good: verified
 * twice on hardware (Dec 2, the second time with the app on top) that a pinch with no ActionRole.PRIMARY button on
 * screen ends the session instead of clicking a tile. The home cards spell out the gestures in big type instead.
 */
const val BIG_BUTTONS = false

class MetaDisplayRenderer(
    private val holder: MetaSessionHolder,
    /** Where the last glance card is saved as glance.png (app files dir) for checking the design off the glasses. */
    private val debugDir: java.io.File? = null,
) : DisplayRenderer {
  override val support = CapabilitySupport.SDK_VERIFIED
  private val _last = MutableStateFlow<HudDisplay?>(null)
  override val lastRendered: StateFlow<HudDisplay?> = _last.asStateFlow()

  @Volatile private var latestRequest = 0

  private val _clicks = MutableSharedFlow<String>(extraBufferCapacity = 16)
  override val clicks: SharedFlow<String> = _clicks.asSharedFlow()

  private fun clicked(id: String) {
    android.util.Log.i("CardScoutMeta", "display button clicked: $id")
    _clicks.tryEmit(id)
  }

  override suspend fun render(display: HudDisplay, buttons: List<HudButton>): HwResult<Unit> {
    android.util.Log.i("CardScoutMeta", "render '${display.headline}' buttons=${buttons.map { it.id }}")
    // A newer card asked for while this one waited (e.g. on a reconnecting display) wins, so a "Thinking…" card can't
    // land on top of the answer (seen on hardware, Dec 2).
    val request = ++latestRequest
    val target = when (val r = holder.ensureDisplay(capability)) {
      is HwResult.Ok -> r.value
      is HwResult.Err -> return r
    }
    if (request != latestRequest) return HwResult.Ok(Unit)
    val hud = HudFormatter.normalize(display)
    // DAT has two text colours and system icons, so the skill or verdict is carried by the icon, never by colour.
    val accentIcon =
        if (hud.layoutValue == HudLayout.ERROR) IconName.EXCLAMATION_CIRCLE
        else SKILL_ICONS[hud.icon] ?: when (hud.accentValue) {
          Accent.GREEN -> IconName.CHECKMARK_CIRCLE
          Accent.AMBER -> IconName.EXCLAMATION_TRIANGLE
          Accent.RED -> IconName.X
          Accent.BLUE, Accent.VIOLET, Accent.TEAL -> IconName.I_CIRCLE
        }
    // Big glance card (one symbol + big text, drawn as an image); DAT's own text layout if the image is refused.
    val glance = runCatching { GlanceCard.renderPng(hud) }.getOrNull()
    if (glance != null) {
      debugDir?.let { dir -> runCatching { java.io.File(dir, "glance.png").writeBytes(glance) } }
      val uri = PalettePng.dataUri(glance)
      val primary = buttons.firstOrNull { it.primary } ?: buttons.firstOrNull()
      val accent = GlanceCard.accentOf(hud)
      // Big drawn buttons (BIG_BUTTONS): each a tappable box holding its own image; else DAT's small native buttons.
      val tiles = if (BIG_BUTTONS) buttons.map { b -> b to PalettePng.dataUri(GlanceCard.renderButtonPng(b.label, b === primary, accent)) } else emptyList()
      suspend fun send() =
          target.sendContent {
            flexBox(direction = Direction.COLUMN, gap = 4, padding = 0) {
              image(uri = uri, bitmap = null, sizePreset = ImageSize.FILL)
              if (tiles.isNotEmpty()) {
                flexBox(direction = Direction.ROW, gap = 12) {
                  tiles.forEach { (b, tile) ->
                    flexBox(flexGrow = 1f, onClick = { clicked(b.id) }) { image(uri = tile, bitmap = null, sizePreset = ImageSize.FILL) }
                  }
                }
              } else if (buttons.isNotEmpty()) {
                buttonGroup {
                  buttons.forEach { b ->
                    if (b === primary) button(label = b.label, style = ButtonStyle.PRIMARY, onClick = { clicked(b.id) }, actionRole = ActionRole.PRIMARY)
                    else button(label = b.label, style = ButtonStyle.OUTLINE, onClick = { clicked(b.id) })
                  }
                }
              }
            }
          }
      var sent = send()
      // a timeout means the glasses were busy (e.g. a photo still transferring), not that the card was refused: retry,
      // and never fall back to the text layout for it (that would time out too and replace the new design)
      repeat(2) {
        val e = sent.errorOrNull() ?: return@repeat
        // DAT reports a busy link (DisplaySession: "Timeout waiting for display response") as a generic
        // "Failed to render display content"; only a superseded card is not worth retrying
        if (e.description.contains("Superseded", ignoreCase = true)) return@repeat
        android.util.Log.w("CardScoutMeta", "glance timed out; retrying")
        kotlinx.coroutines.delay(800)
        if (request != latestRequest) return HwResult.Ok(Unit)
        sent = send()
      }
      val err = sent.errorOrNull()
      // "Superseded by new display request": a newer card replaced this one in flight; that is not a refusal
      if (err == null || err.description.contains("Superseded", ignoreCase = true)) {
        android.util.Log.i("CardScoutMeta", "glance sent: ${glance.size / 1024} KB" + if (err != null) " (superseded)" else "")
        _last.value = hud
        return HwResult.Ok(Unit)
      }
      // Every failure seen on hardware was the link (busy, timed out, device disconnected), never the image itself:
      // report it (recovery re-sends the current card) rather than swapping the design for DAT's text layout.
      android.util.Log.w("CardScoutMeta", "glance not shown: ${err.description}")
      return HwResult.Err(HardwareError.DeviceFailure(capability, "sendContent: ${err.description}"))
    }
    val result =
        target.sendContent {
          // The primary button carries ActionRole.PRIMARY (as Meta's DisplayAccess sample does for "Next"), so a pinch
          // triggers it without first swiping focus onto it; swipes still move focus to the other buttons.
          val primary = buttons.firstOrNull { it.primary } ?: buttons.firstOrNull()
          flexBox(direction = Direction.COLUMN, gap = 8, padding = 24) {
            val kicker = hud.kicker
            if (kicker != null) {
              // Everyday card: icon + small label, then the answer as the heading, then 1-3 bullets
              flexBox(direction = Direction.ROW, gap = 8, crossAlignment = Alignment.CENTER) {
                icon(name = accentIcon, style = IconStyle.FILLED)
                text(kicker, style = TextStyle.META, color = TextColor.SECONDARY)
              }
              if (hud.headline.isNotBlank()) text(hud.headline, style = TextStyle.HEADING)
            } else {
              flexBox(direction = Direction.ROW, gap = 12, crossAlignment = Alignment.CENTER) {
                icon(name = accentIcon, style = IconStyle.FILLED)
                text(hud.headline, style = TextStyle.HEADING)
              }
            }
            hud.subhead?.let { text(it, style = TextStyle.META, color = TextColor.SECONDARY) }
            hud.verdict?.let { verdict ->
              flexBox(padding = 12, background = FlexBoxBackground.CARD) {
                text(verdict, style = TextStyle.HEADING)
              }
            }
            hud.lines.forEach { line -> text(if (kicker != null && hud.layoutValue != HudLayout.STEP && hud.layoutValue != HudLayout.CAPTIONS) "• $line" else line, style = TextStyle.BODY) }
            hud.footer?.let { text(it, style = TextStyle.META, color = TextColor.SECONDARY) }
            if (buttons.isNotEmpty()) {
              buttonGroup {
                buttons.forEach { b ->
                  if (b === primary) {
                    button(label = b.label, style = ButtonStyle.PRIMARY, onClick = { clicked(b.id) },
                        actionRole = ActionRole.PRIMARY)
                  } else {
                    button(label = b.label, style = ButtonStyle.OUTLINE, onClick = { clicked(b.id) })
                  }
                }
              }
            }
          }
        }
    val error = result.errorOrNull()
    if (error != null) return HwResult.Err(HardwareError.DeviceFailure(capability, "sendContent: ${error.description}"))
    _last.value = hud
    return HwResult.Ok(Unit)
  }

  override suspend fun clear(): HwResult<Unit> {
    val target = when (val r = holder.ensureDisplay(capability)) {
      is HwResult.Ok -> r.value
      is HwResult.Err -> return r
    }
    val error = target.clearDisplay().errorOrNull()
    if (error != null) return HwResult.Err(HardwareError.DeviceFailure(capability, "clearDisplay: ${error.description}"))
    _last.value = null
    return HwResult.Ok(Unit)
  }
}

// =================================================================================================
// Neural Band / glasses inputs (experimental in DAT 1.1.0)
// =================================================================================================

/**
 * Verified: `session.addInputs(InputsConfiguration(sources, consumeBack))`, `inputs.events`,
 * `inputs.state`, `inputs.errors`; InputEvent subclasses Nav/Select/Back/Button/Capture/Drag;
 * InputSource {CAPTOUCH, NEURAL_BAND, CAPTURE_BUTTON, ACTION_BUTTON, NEURAL_BAND_DRAG, UNKNOWN}
 * — docs `inputs`, skills/inputs, javap mwdat-inputs 1.1.0.
 *
 * We request NEURAL_BAND (pinch/tap → Select, swipes → Nav) but deliberately NOT
 * NEURAL_BAND_DRAG: subscribing consumes those gestures, and the band drag is what scrolls display
 * content natively (BirdSpotter attachInputsIfNeeded comment). Inputs must be enabled for the app
 * in Wearables Developer Center; no runtime Permission exists. NOT TESTED ON HARDWARE.
 *
 * TODO(hardware): known issue — after doff/don with Wear Detection on, inputs stop; re-add the
 *  capability when Device.donState returns to DONNED (docs knownissues).
 */
class MetaNeuralBandInput(
    private val scope: CoroutineScope,
    private val holder: MetaSessionHolder,
) : NeuralBandInput {
  override val support = CapabilitySupport.SDK_VERIFIED
  private val _phase = MutableStateFlow(InputPhase.INACTIVE)
  override val phase: StateFlow<InputPhase> = _phase.asStateFlow()
  private val _events = MutableSharedFlow<GlassesInputEvent>(extraBufferCapacity = 64)
  override val events: SharedFlow<GlassesInputEvent> = _events.asSharedFlow()
  private var jobs = emptyList<Job>()

  override suspend fun start(): HwResult<Unit> {
    if (_phase.value == InputPhase.ACTIVE) return HwResult.Ok(Unit)
    _phase.value = InputPhase.ACTIVATING
    val config =
        InputsConfiguration(
            // Verified on hardware (Ray-Ban Display, Dec 2026): claiming NEURAL_BAND took pinches away from the display's
            // own button handling and the glasses ended our session on every pinch. Band pinch/swipe are left to the
            // display (HudButton clicks come back via MetaDisplayRenderer.clicks), as Meta's BirdSpotter sample does.
            // NEURAL_BAND_DRAG is not claimed either: on hardware its thumb-slide values were tiny (~0.01-0.03) and
            // direction-inconsistent, and the glasses ended our session after slides. One pinch does everything instead.
            sources = setOf(InputSource.CAPTOUCH, InputSource.CAPTURE_BUTTON, InputSource.ACTION_BUTTON),
            consumeBack = true,
        )
    val inputs = when (val r = holder.ensureInputs(capability, config)) {
      is HwResult.Ok -> r.value
      is HwResult.Err -> {
        _phase.value = InputPhase.FAILED
        return r
      }
    }
    jobs.forEach { it.cancel() }
    jobs =
        listOf(
            scope.launch { inputs.events.collect { e -> _events.emit(e.toEvent()) } },
            scope.launch {
              inputs.state.collect { s ->
                _phase.value =
                    when (s) {
                      InputsState.ACTIVE -> InputPhase.ACTIVE
                      InputsState.ACTIVATING -> InputPhase.ACTIVATING
                      InputsState.INACTIVE, InputsState.DEACTIVATING ->
                          if (_phase.value == InputPhase.FAILED) InputPhase.FAILED else InputPhase.INACTIVE
                    }
              }
            },
            scope.launch {
              // `errors` is a StateFlow holding the last error (null until something fails).
              inputs.errors.collect { err -> if (err != null) _phase.value = InputPhase.FAILED }
            },
        )
    // Docs: activation times out after 10 s.
    val reached = withTimeoutOrNull(12_000) { inputs.state.first { it == InputsState.ACTIVE } }
    if (reached == null) {
      val err = inputs.errors.value
      _phase.value = InputPhase.FAILED
      return HwResult.Err(
          if (err != null) HardwareError.DeviceFailure(capability, "${err.name}: ${err.description}")
          else HardwareError.Timeout(capability, "Inputs did not become ACTIVE"))
    }
    return HwResult.Ok(Unit)
  }

  override suspend fun stop() {
    jobs.forEach { it.cancel() }
    jobs = emptyList()
    holder.releaseInputs()
    _phase.value = InputPhase.INACTIVE
  }

  private fun InputEvent.toEvent(): GlassesInputEvent {
    val origin = source.toOrigin()
    return when (this) {
      is InputEvent.Nav -> GlassesInputEvent.Nav(direction.toNavDir(), origin, timestampMs)
      is InputEvent.Select -> GlassesInputEvent.Select(origin, timestampMs)
      is InputEvent.Back -> GlassesInputEvent.Back(origin, timestampMs)
      is InputEvent.Button ->
          when (button) {
            ButtonType.ACTION -> GlassesInputEvent.ActionButton(origin, timestampMs)
          }
      is InputEvent.Capture ->
          GlassesInputEvent.Capture(
              when (pressType) {
                CapturePressType.SHORT_PRESS -> CapturePress.SHORT
                CapturePressType.HOLD -> CapturePress.HOLD
                CapturePressType.DOUBLE_PRESS -> CapturePress.DOUBLE
              },
              origin,
              timestampMs,
          )
      is InputEvent.Drag -> {
          Log.i("CardScoutMeta", "drag ${action} x=$x y=$y dx=$dx dy=$dy")
          GlassesInputEvent.Drag(
              when (action) {
                DragAction.DOWN -> DragPhase.DOWN
                DragAction.MOVE -> DragPhase.MOVE
                DragAction.UP -> DragPhase.UP
              },
              x, y, dx, dy, origin, timestampMs,
          )
      }
    }
  }

  private fun InputSource.toOrigin(): InputOrigin =
      when (this) {
        InputSource.CAPTOUCH -> InputOrigin.TOUCHPAD
        InputSource.NEURAL_BAND -> InputOrigin.NEURAL_BAND
        InputSource.CAPTURE_BUTTON -> InputOrigin.CAPTURE_BUTTON
        InputSource.ACTION_BUTTON -> InputOrigin.ACTION_BUTTON
        InputSource.NEURAL_BAND_DRAG -> InputOrigin.NEURAL_BAND_DRAG
        InputSource.UNKNOWN -> InputOrigin.UNKNOWN
      }

  private fun NavDirection.toNavDir(): NavDir =
      when (this) {
        NavDirection.UP -> NavDir.UP
        NavDirection.DOWN -> NavDir.DOWN
        NavDirection.LEFT -> NavDir.LEFT
        NavDirection.RIGHT -> NavDir.RIGHT
      }
}

// =================================================================================================
// Factory
// =================================================================================================

object MetaGlassesFactory {
  /**
   * Builds the real-device [GlassesDevice]. [bridge] must be attached to the foreground activity
   * for registration and permission flows.
   */
  fun create(context: Context, scope: CoroutineScope, bridge: MetaActivityBridge): GlassesDevice {
    val app = context.applicationContext
    val holder = MetaSessionHolder(scope)
    return GlassesDevice(
        backend = HardwareBackend.META,
        connection = MetaConnectionManager(app, scope, holder, bridge),
        permissions = MetaPermissionsManager(app, bridge),
        camera = MetaCameraCapture(app, holder),
        stream = MetaCameraStream(app, scope, holder),
        audio = MetaAudioIO(app, holder),
        display = MetaDisplayRenderer(holder, context.getExternalFilesDir(null)),
        input = MetaNeuralBandInput(scope, holder),
        status = MetaDeviceStatus(scope),
        simulator = null,
        onClose = { scope.launch { holder.stop() } },
    )
  }
}

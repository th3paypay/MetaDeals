package com.cardscout.glasses.ui

import android.app.Application
import android.net.Uri
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.cardscout.glasses.AppGraph
import com.cardscout.glasses.CardScoutApplication
import com.cardscout.glasses.FlavorAction
import com.cardscout.glasses.api.ApiResult
import com.cardscout.glasses.api.ConditionHint
import com.cardscout.glasses.api.ScanSource
import com.cardscout.glasses.api.ScanUpload
import com.cardscout.glasses.api.VariantHint
import com.cardscout.glasses.api.errorMessage
import com.cardscout.glasses.data.AppSettings
import com.cardscout.glasses.hardware.Capability
import com.cardscout.glasses.hardware.CapturePress
import com.cardscout.glasses.hardware.GlassesDevice
import com.cardscout.glasses.hardware.GlassesInputEvent
import com.cardscout.glasses.hardware.GlassesPermission
import com.cardscout.glasses.hardware.HardwareBackend
import com.cardscout.glasses.hardware.HudButton
import com.cardscout.glasses.hardware.HwResult
import com.cardscout.glasses.hardware.LinkPhase
import com.cardscout.glasses.hardware.NavDir
import com.cardscout.glasses.hardware.PermissionState
import com.cardscout.glasses.hud.HudFormatter
import com.cardscout.glasses.input.AppAction
import com.cardscout.glasses.input.InputActionMapper
import com.cardscout.glasses.model.GlassesMode
import com.cardscout.glasses.model.HudDisplay
import com.cardscout.glasses.model.HudLayout
import com.cardscout.glasses.model.LifeAnswer
import com.cardscout.glasses.model.ScanResult
import com.cardscout.glasses.model.VoiceIntent
import com.cardscout.glasses.util.ImageUtils
import com.cardscout.glasses.service.GlassesLinkService
import com.cardscout.glasses.voice.Speaker
import com.cardscout.glasses.voice.SpeechResult
import java.time.LocalDateTime
import java.time.format.DateTimeFormatter
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.async
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharingStarted
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.flatMapLatest
import kotlinx.coroutines.flow.onEach
import kotlinx.coroutines.flow.stateIn
import kotlinx.coroutines.flow.takeWhile
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull

enum class Tab(val title: String) { CONNECT("Connect"), SCAN("Scan"), RESULT("Result"), HISTORY("History"), SETTINGS("Settings") }

/** Photo bytes for preview; identity equality on purpose (no array compare on recomposition). */
class PhotoPreview(val jpeg: ByteArray, val source: ScanSource)

data class UiState(
    val tab: Tab = Tab.CONNECT,
    val busy: String? = null,
    val message: String? = null,
    val askingPrice: String = "",
    val hint: String = "",
    val condition: ConditionHint? = null,
    val variant: VariantHint? = null,
    val photo: PhotoPreview? = null,
    val scan: ScanResult? = null,
    val pageIndex: Int = 0,
    /** Everyday (Scout) or Deals (cards, items, eBay). */
    val mode: GlassesMode = GlassesMode.LIFE,
    /** Cards for what's on the HUD now; empty = the mode's home card, where a swipe switches mode. */
    val pages: List<HudDisplay> = emptyList(),
    val lifeId: String? = null,
    val hud: HudDisplay = HudFormatter.home(GlassesMode.LIFE),
    val glassesHudStatus: String? = null,
    val voiceTranscript: String? = null,
    val history: List<ScanResult> = emptyList(),
    val historyLoading: Boolean = false,
    val historyError: String? = null,
    val historyThisSessionOnly: Boolean = true,
    val backendStatus: String? = null,
    val testLog: List<String> = emptyList(),
    val inputLog: List<String> = emptyList(),
)

@OptIn(ExperimentalCoroutinesApi::class)
class AppViewModel(application: Application) : AndroidViewModel(application) {
  val graph: AppGraph = (application as CardScoutApplication).graph
  private val mapper = InputActionMapper()

  private val _ui = MutableStateFlow(UiState())
  val ui: StateFlow<UiState> = _ui.asStateFlow()
  /** Answers are also spoken: the display is a glance HUD below-right of your view, the speakers are always there. */
  private val speaker by lazy { Speaker(getApplication()) }

  val glasses: StateFlow<GlassesDevice> = graph.glasses
  val settings: StateFlow<AppSettings?> = graph.settings.settings.stateIn(viewModelScope, SharingStarted.Eagerly, null)
  val metaAvailable: Boolean get() = graph.hooks.metaAvailable
  val flavorName: String get() = graph.hooks.flavorName

  // ---------------------------------------------------------------------------------------------
  // Never reconnect on our own. Verified on hardware (Dec 2): leaving for the glasses home (thumb + middle finger) ends
  // the session with either SESSION_ENDED_BY_DEVICE or a bare STOP_ERROR_SESSION_UNAVAILABLE, the same as a real drop,
  // and every automatic reconnect pulled the wearer back into CardScout. They come back with "Hey Meta, start
  // CardScout" or Connect in the phone app, which open on the home card.

  private var wantConnected = false

  private fun watchLink() = viewModelScope.launch {
    var was = LinkPhase.DISCONNECTED
    graph.glasses.flatMapLatest { it.connection.status }.collect { st ->
      val now = st.phase
      if (was == LinkPhase.CONNECTED && now != LinkPhase.CONNECTED && wantConnected) {
        if (ownDrop() && recoverJob?.isActive != true) {
          log("link dropped right after our photo (${st.detail}); recovering")
          recoverJob = recover()
        } else {
          log("glasses closed CardScout (${st.detail}); waiting for \"Hey Meta, open Scout\"")
          GlassesLinkService.start(getApplication(), GlassesLinkService.READY)
        }
      }
      was = now
    }
  }

  /**
   * The one drop we did cause: after a photo the camera stops and the glasses switch Bluetooth from their fast link
   * back to low power; that switch sometimes fails and tears the whole link down (verified on hardware, Dec 2: "failed
   * to switch from MEDIUM to LOW link"). The wearer didn't leave, so a drop within [OWN_DROP_MS] of our photo is
   * recovered: reconnect and put the current card (often the answer that arrived meanwhile) back.
   */
  private var ownDropUntil = 0L
  private var recoverJob: kotlinx.coroutines.Job? = null
  private val OWN_DROP_MS = 12_000L

  /** Set at each photo, cleared once a result card is on the glasses: a drop in between loses the answer. */
  private var awaitingResultUntil = 0L

  private fun ownDrop(): Boolean = System.currentTimeMillis().let { it < ownDropUntil || it < awaitingResultUntil }

  private suspend fun capturePhoto(device: com.cardscout.glasses.hardware.GlassesDevice, still: Boolean = false,
                                   onTaken: () -> Unit = {}, fine: Boolean = false): HwResult<com.cardscout.glasses.hardware.CapturedPhoto> {
    cameraIdleJob?.cancel()  // the minute-later camera release must not land on a stacked scan's photo in flight
    return (if (still) device.camera.captureStill(onTaken, fine) else device.camera.capturePhoto().also { onTaken() }).also {
        val now = System.currentTimeMillis()
        ownDropUntil = now + OWN_DROP_MS
        awaitingResultUntil = now + 90_000
        cameraIdleJob?.cancel()
        cameraIdleJob = viewModelScope.launch { kotlinx.coroutines.delay(CAMERA_IDLE_MS); releaseCamera() }
      }
  }

  /**
   * The camera stays on after a photo (turning it off mid-look made the glasses drop the link, see MetaCameraCapture)
   * and goes off a minute after the last photo (so the next look skips the ~1.3 s start). Turning it
   * off can still drop the link, so that drop is marked as ours and recovered (back to the same card).
   */
  private var cameraIdleJob: kotlinx.coroutines.Job? = null
  private val CAMERA_IDLE_MS = 60_000L

  /**
   * The glasses mic and a running camera stream together overload the Bluetooth link (verified Dec 2: a look's
   * question was lost; a Claude reply right after a photo turn never got heard), so the camera kept on after a photo
   * is turned off before listening. The link switch that follows is marked as our own drop, so it is recovered.
   */
  private suspend fun cameraOffForMic() {
    val g = glasses.value
    if (g.backend != HardwareBackend.META || cameraIdleJob?.isActive != true) return
    cameraIdleJob?.cancel()
    ownDropUntil = System.currentTimeMillis() + OWN_DROP_MS
    g.camera.release()
    delay(500)
  }

  private fun releaseCamera() {
    cameraIdleJob?.cancel()
    val g = glasses.value
    if (g.backend != HardwareBackend.META) return
    viewModelScope.launch {
      ownDropUntil = System.currentTimeMillis() + OWN_DROP_MS
      g.camera.release()
    }
  }

  /** Speech meant for the glasses; held while the link is down (it would play on the phone) and said on recovery. */
  private var pendingSpeech: String? = null

  private fun say(text: String) {
    val g = glasses.value
    if (g.backend == HardwareBackend.META && g.connection.status.value.phase != LinkPhase.CONNECTED) {
      pendingSpeech = text
      return
    }
    pendingSpeech = null
    if (g.backend == HardwareBackend.META && !mediaGoesToGlasses()) {
      // Media audio is on another Bluetooth device (seen on hardware: the user's car took A2DP and the answers played
      // there). Speak over the glasses' call audio (HFP) instead: mono voice quality, but always the glasses.
      viewModelScope.launch {
        val routed = g.audio.routeInputToGlasses()
        if (routed is HwResult.Ok) {
          kotlinx.coroutines.delay(600)  // let the SCO link come up
          speaker.say(text, call = true) { viewModelScope.launch { g.audio.releaseRoute() } }
        } else {
          speaker.say(text)
        }
      }
      return
    }
    speaker.say(text)
  }

  /** True when the phone's media audio currently plays on the glasses (they are the active A2DP device). */
  private fun mediaGoesToGlasses(): Boolean {
    if (android.os.Build.VERSION.SDK_INT < 33) return true
    val am = getApplication<Application>().getSystemService(android.media.AudioManager::class.java)
    val media = android.media.AudioAttributes.Builder().setUsage(android.media.AudioAttributes.USAGE_MEDIA).build()
    val glasses = am.getDevices(android.media.AudioManager.GET_DEVICES_OUTPUTS)
        .filter { d -> d.productName.toString().lowercase().let { it.contains("meta") || it.contains("ray-ban") || it.contains("rb display") } }
        .map { it.address }.toSet()
    return am.getAudioDevicesForAttributes(media).any { it.address in glasses }
  }

  private fun recover() = viewModelScope.launch {
    for (wait in longArrayOf(1_500, 2_500, 4_000, 6_000, 10_000)) {
      kotlinx.coroutines.delay(wait)
      val device = glasses.value
      if (device.connection.status.value.phase == LinkPhase.CONNECTED || device.connection.connect() is HwResult.Ok) {
        log("✔ recovered after the photo")
        pushHud(_ui.value.hud)
        pendingSpeech?.let { say(it) }
        return@launch
      }
    }
    log("could not recover the link")
    GlassesLinkService.start(getApplication(), GlassesLinkService.READY)
  }

  /**
   * Verified on hardware: right after a (re)connect the glasses can ack a card yet not show it (display still coming
   * up), leaving a blank screen. Re-send the current card twice shortly after, unless something newer was shown.
   */
  private fun resendSoon() = viewModelScope.launch {
    val shown = _ui.value.hud
    // one late re-send: an image card takes a few seconds over Bluetooth, and re-sending earlier restarts the transfer
    for (wait in longArrayOf(6_000)) {
      kotlinx.coroutines.delay(wait)
      if (_ui.value.hud != shown || _ui.value.busy != null) return@launch
      pushHud(shown)
    }
  }

  /**
   * Buttons for the card on the glasses. On Ray-Ban Display a pinch clicks the focused button (the card itself = the
   * primary one) and a swipe moves focus, so every screen offers the next natural step.
   */
  private fun buttonsFor(hud: HudDisplay): List<HudButton> {
    val base = baseButtons(hud)
    if (base.isEmpty()) return base
    // The app owns focus: swipes move it (verified: the glasses don't move focus off an ActionRole.PRIMARY button),
    // and the focused button is the one drawn as PRIMARY, which a pinch activates.
    val key = hud.headline + "|" + _ui.value.pageIndex + "|" + _ui.value.mode
    if (key != focusKey) {
      focusKey = key
      focusIndex = 0
    }
    val f = ((focusIndex % base.size) + base.size) % base.size
    return base.mapIndexed { i, b -> b.copy(primary = i == f) }
  }

  private var focusKey = ""
  private var focusIndex = 0

  /** Swipe on the glasses: move the highlight between the card's buttons. */
  private fun moveFocus(delta: Int) {
    val hud = _ui.value.hud
    if (baseButtons(hud).size < 2) return
    focusIndex += delta
    viewModelScope.launch { pushHud(hud) }
  }

  private fun baseButtons(hud: HudDisplay): List<HudButton> {
    val s = _ui.value
    // the page set's contextual action (price it / list it), offered on its last page next to Done
    val action = s.pages.firstNotNullOfOrNull { it.action }?.let { a ->
      when (a) {
        "price" -> HudButton("price", "Price it")
        "list" -> HudButton("list", "List it")
        else -> null
      }
    }
    val look = when (s.mode) {
      GlassesMode.LIFE -> HudButton("look", "Look", primary = true)
      GlassesMode.CHAT -> HudButton("look", "Talk", primary = true)
      else -> HudButton("look", "Scan", primary = true)
    }
    return when {
      hud.layoutValue == HudLayout.CAPTIONS -> listOf(HudButton("stop", "Stop", primary = true))
      hud.layoutValue == HudLayout.PROGRESS -> emptyList()
      // the eBay APPROVE gate: Cancel holds focus, so posting takes a deliberate swipe and pinch
      hud.layoutValue == HudLayout.CONFIRM -> listOf(HudButton("cancel", "Cancel", primary = true), HudButton("approve", "Approve"))
      hud === HudFormatter.LAUNCH || hud.headline == "Thinking…" || hud.headline.startsWith("Looking") || hud.headline.startsWith("Capturing") ||
          hud.headline.startsWith("Listening") -> emptyList()
      // plain ASCII labels only: with "Everyday →" the glasses ended the session as the button was highlighted
      s.pages.isEmpty() && s.mode == GlassesMode.CHAT ->
          listOf(look, HudButton("chatphoto", "Photo"), HudButton("switch", s.mode.next().label))
      // a Claude reply: keep talking (Reply), or talk with a new photo
      s.mode == GlassesMode.CHAT && s.pageIndex >= s.pages.lastIndex ->
          listOf(HudButton("reply", "Reply", primary = true), HudButton("chatphoto", "Photo"), HudButton("done", "Done"))
      s.pages.isEmpty() && s.mode == GlassesMode.ITEMS ->
          listOf(look, HudButton("shelf", "Shelf"), HudButton("switch", s.mode.next().label))
      s.pages.isEmpty() -> listOf(look, HudButton("switch", s.mode.next().label))
      s.pageIndex < s.pages.lastIndex -> listOf(HudButton("next", "Next", primary = true), HudButton("done", "Done"))
      else -> listOf(HudButton("done", "Done", primary = true), action ?: look.copy(primary = false))
    }
  }

  private fun onDisplayClick(id: String) {
    log(inputLog = "display click: $id")
    when (id) {
      "look" -> onAction(AppAction.SCAN)
      "ask" -> askByVoice()
      "next" -> page(+1)
      "done" -> dismiss()
      "switch" -> setMode(_ui.value.mode.next())
      "cards" -> scanIn(GlassesMode.CARDS)
      "items" -> scanIn(GlassesMode.ITEMS)
      "stop" -> stopCaptions()
      "shelf" -> scanShelfFromGlasses()
      "reply" -> chatTurn(photo = false)
      "chatphoto" -> chatTurn(photo = true)
      "price" -> handleVoice("price it")
      "list" -> handleVoice("list it")
      "approve" -> handleVoice("approve")
      "cancel" -> handleVoice("cancel")
    }
  }

  /**
   * "Hey Meta, open Scout" … "cards": Meta hands apps no words with the launch (DAT 1.1: LaunchApp carries only a
   * response handle), so Scout listens for one word right after it opens and goes straight there: "cards" → card
   * photo, "deals" → item photo ("shelf" → shelf photo), "Claude" → listening, anything else is an Everyday question
   * about a photo; silence leaves the home card (never a scan of the wrong kind).
   */
  private var lastVoiceLaunch = 0L

  private suspend fun voiceLaunch() {
    // the stream's LaunchApp and Meta's launch intent can both arrive for one "Hey Meta"
    val now = System.currentTimeMillis()
    if (now - lastVoiceLaunch < 5_000) return
    lastVoiceLaunch = now
    log("voice launch")
    if (glasses.value.connection.status.value.phase != LinkPhase.CONNECTED) {
      connect().join()
      if (glasses.value.connection.status.value.phase != LinkPhase.CONNECTED) return
    }
    if (_ui.value.busy != null) return
    _ui.update { it.copy(pages = emptyList(), lifeId = null) }
    pushHud(HudFormatter.LAUNCH)
    resendSoon()
    cameraOffForMic()
    // up to 4 s to start talking (the wearer has only just heard Meta hand over), done 1 s after they pause
    val said = kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.IO) {
      listenForQuestion(maxHalfSeconds = 12, startHalfSeconds = 8, pauseHalfSeconds = 2)
    }
    log("voice launch heard: $said")
    val words = said?.lowercase() ?: ""
    when {
      said == null -> setMode(_ui.value.mode)  // said nothing: the home card
      LAUNCH_SHELF_RE.containsMatchIn(words) -> { setMode(GlassesMode.ITEMS); scanShelfFromGlasses() }
      SCAN_DEALS_RE.containsMatchIn(words) -> scanIn(GlassesMode.ITEMS)
      SCAN_CARDS_RE.containsMatchIn(words) -> scanIn(GlassesMode.CARDS)
      LAUNCH_CHAT_RE.containsMatchIn(words) -> { setMode(GlassesMode.CHAT); chatTurn(photo = false) }
      else -> { setMode(GlassesMode.LIFE); lookFromGlasses(question = said) }  // a question about what's in view
    }
  }

  private val LAUNCH_SHELF_RE = Regex("\\b(?:shel(?:f|ves)|aisle|bulk)\\b")
  private val LAUNCH_CHAT_RE = Regex("\\b(?:claude|cloud|clod|chat|talk|brain)\\b")

  /** "scan cards" → Cards, "scan for deals" / thrift words → Deals; null when neither was said. */
  private fun scanTarget(said: String): GlassesMode? = when {
    SCAN_DEALS_RE.containsMatchIn(said) -> GlassesMode.ITEMS
    SCAN_CARDS_RE.containsMatchIn(said) -> GlassesMode.CARDS
    else -> null
  }

  private val SCAN_CARDS_RE = Regex("\\b(?:cards?|pok[eé]mon|binder)\\b")
  private val SCAN_DEALS_RE = Regex("\\b(?:deals?|thrift\\w*|items?|resale|flip)\\b")

  /** Switch to [mode] and take the scan photo right away. */
  private fun scanIn(mode: GlassesMode) {
    if (_ui.value.mode != mode) setMode(mode)
    if (mode == GlassesMode.ITEMS) scanItemFromGlasses() else scanFromGlasses()
  }

  init {
    watchLink()
    GlassesLinkService.start(getApplication(), GlassesLinkService.READY)
    viewModelScope.launch { graph.voiceLaunches.collect { graph.voiceLaunches.resetReplayCache(); voiceLaunch() } }
    // the phone's quick-settings tile: connect (or show the home card again)
    viewModelScope.launch {
      graph.connectRequests.collect {
        graph.connectRequests.resetReplayCache()
        if (glasses.value.connection.status.value.phase == LinkPhase.CONNECTED) setMode(_ui.value.mode) else connect()
      }
    }
    viewModelScope.launch { graph.glasses.flatMapLatest { it.display.clicks }.collect { onDisplayClick(it) } }
    viewModelScope.launch {
      val mode = GlassesMode.parse(graph.settings.current().mode) ?: GlassesMode.LIFE
      _ui.update { it.copy(mode = mode, hud = if (it.pages.isEmpty()) HudFormatter.home(mode) else it.hud) }
    }
    // Glasses / Neural Band input → app actions (re-subscribes when the backend toggles).
    viewModelScope.launch {
      graph.glasses
          .flatMapLatest { it.input.events }
          .onEach { e -> log(inputLog = describe(e)) }
          .let { mapper.actions(it) }
          .collect { action -> onAction(action) }
    }
  }

  fun extraActions(): List<FlavorAction> = graph.hooks.extraConnectActions(glasses.value)

  // ---------------------------------------------------------------------------------------------
  // Navigation / simple state

  fun select(tab: Tab) = _ui.update { it.copy(tab = tab) }

  fun consumeMessage() = _ui.update { it.copy(message = null) }

  fun setAskingPrice(v: String) = _ui.update { it.copy(askingPrice = v.filter { c -> c.isDigit() || c == '.' }.take(10)) }

  fun setHint(v: String) = _ui.update { it.copy(hint = v.take(80)) }

  fun setCondition(v: ConditionHint?) = _ui.update { it.copy(condition = v) }

  fun setVariant(v: VariantHint?) = _ui.update { it.copy(variant = v) }

  private fun toast(msg: String) = _ui.update { it.copy(message = msg) }

  private fun log(test: String? = null, inputLog: String? = null) =
      _ui.update { s ->
        s.copy(
            testLog = if (test != null) (listOf(test) + s.testLog).take(30) else s.testLog,
            inputLog = if (inputLog != null) (listOf(inputLog) + s.inputLog).take(20) else s.inputLog,
        )
      }

  private inline fun busy(label: String, block: () -> Unit) {
    _ui.update { it.copy(busy = label) }
    try {
      block()
    } finally {
      _ui.update { it.copy(busy = null) }
    }
  }

  // ---------------------------------------------------------------------------------------------
  // Connection & capability checks

  fun setUseRealGlasses(value: Boolean) = viewModelScope.launch { graph.settings.setUseRealGlasses(value) }

  fun connect() =
      viewModelScope.launch {
        busy("Connecting to glasses…") {
          val device = glasses.value
          when (val r = device.connection.connect()) {
            is HwResult.Ok -> {
              log("✔ connected (${device.backend.label})")
              // Real glasses: no Inputs capability. Our session stays connected while the wearer is on the glasses'
              // home screen, and claiming the touchpad/camera button there turned ordinary taps into accidental
              // scans ("Capture failed" over the home screen, verified). Everything goes through our own card's
              // buttons (pinch) and the spoken words after a pinch instead.
              if (device.backend != HardwareBackend.META) {
                val input = device.input.start()
                log(if (input is HwResult.Ok) "✔ input capability active" else "✖ input: ${(input as HwResult.Err).error.message}")
              }
              wantConnected = true
              GlassesLinkService.start(getApplication(), "Connected to your glasses")
              _ui.update { it.copy(pages = emptyList(), lifeId = null) }  // a fresh connection starts on the home card
              pushHud(HudFormatter.home(_ui.value.mode))
              resendSoon()
            }
            is HwResult.Err -> {
              log("✖ connect: ${r.error.message}")
              toast(r.error.message)
            }
          }
        }
      }

  fun disconnect() = viewModelScope.launch {
    wantConnected = false
    GlassesLinkService.start(getApplication(), GlassesLinkService.READY)  // always on: stays ready for "Hey Meta"
    glasses.value.input.stop()
    glasses.value.connection.disconnect()
    log("disconnected")
  }

  fun checkPermission(p: GlassesPermission) = viewModelScope.launch {
    log("permission ${p.name}: " + glasses.value.permissions.check(p).describe())
  }

  fun requestPermission(p: GlassesPermission) = viewModelScope.launch {
    log("request ${p.name}: " + glasses.value.permissions.request(p).describe())
  }

  fun testCapture() = viewModelScope.launch {
    busy("Test capture…") {
      when (val r = ensureCameraPermission().let { if (it != null) HwResult.Err(it) else glasses.value.camera.capturePhoto() }) {
        is HwResult.Ok -> {
          log("✔ photo ${r.value.width}x${r.value.height}, ${r.value.jpeg.size / 1024} KB")
          _ui.update { it.copy(photo = PhotoPreview(r.value.jpeg, r.value.source)) }
        }
        is HwResult.Err -> log("✖ capture: ${r.error.message}")
      }
    }
  }

  fun testStream() = viewModelScope.launch {
    busy("Test stream (5 s)…") {
      val device = glasses.value
      var count = 0
      var size = ""
      val collector = launch { device.stream.frames.collect { f -> count++; size = "${f.width}x${f.height}" } }
      val r = device.stream.start()
      if (r is HwResult.Err) {
        log("✖ stream: ${r.error.message}")
      } else {
        kotlinx.coroutines.delay(5_000)
        log(if (count > 0) "✔ stream: $count frames in 5 s ($size)" else "✖ stream started but no frames")
      }
      collector.cancel()
      device.stream.stop()
    }
  }

  fun testMic() = viewModelScope.launch {
    busy("Measuring mic for 3 s — speak now…") {
      val device = glasses.value
      when (val r = device.audio.measureInputLevel(3_000)) {
        is HwResult.Ok -> log("✔ mic %.1f dBFS peak %.2f via %s".format(r.value.rmsDbfs, r.value.peak, r.value.route.name))
        is HwResult.Err -> log("✖ mic: ${r.error.message}")
      }
      device.audio.releaseRoute()
    }
  }

  fun testDisplay() = viewModelScope.launch {
    val hud = HudFormatter.message("Display test", "If you can read this,", "the HUD works.", accent = "green", footer = LocalDateTime.now().format(DateTimeFormatter.ofPattern("HH:mm:ss")))
    _ui.update { it.copy(hud = hud) }
    val r = glasses.value.display.render(hud)
    log(if (r is HwResult.Ok) "✔ display render accepted (confirm visually on glasses)" else "✖ display: ${(r as HwResult.Err).error.message}")
  }

  fun startInput() = viewModelScope.launch {
    val r = glasses.value.input.start()
    log(if (r is HwResult.Ok) "✔ input active — try a Neural Band pinch / swipe" else "✖ input: ${(r as HwResult.Err).error.message}")
  }

  // ---------------------------------------------------------------------------------------------
  // Simulator controls (mock backend only)

  fun simulate(block: (com.cardscout.glasses.hardware.mock.MockGlassesWorld) -> Unit) {
    glasses.value.simulator?.let(block)
  }

  fun simulateInput(kind: String) {
    val world = glasses.value.simulator ?: return
    val ok =
        when (kind) {
          "pinch" -> world.simulateNeuralBandPinch()
          "double_pinch" -> world.simulateNeuralBandPinch().also { world.simulateNeuralBandPinch() }
          "left" -> world.simulateNeuralBandSwipe(NavDir.LEFT)
          "right" -> world.simulateNeuralBandSwipe(NavDir.RIGHT)
          "capture" -> world.simulateCaptureButton(CapturePress.SHORT)
          "capture_hold" -> world.simulateCaptureButton(CapturePress.HOLD)
          "action" -> world.simulateActionButton()
          else -> false
        }
    if (!ok) toast("Input dropped: connect and start input first (like the real SDK)")
  }

  // ---------------------------------------------------------------------------------------------
  // Scanning

  private suspend fun ensureCameraPermission(): com.cardscout.glasses.hardware.HardwareError? {
    val perms = glasses.value.permissions
    val state = (perms.check(GlassesPermission.CAMERA) as? HwResult.Ok)?.value
    if (state == PermissionState.GRANTED) return null
    // Meta AI asks on the phone (it can reset after a glasses restart): say so on the glasses rather than sit on "Looking…"
    pushHud(HudDisplay(layout = "title", kicker = "PHONE", icon = "warning", accent = "amber", headline = "Check phone",
        lines = listOf("Allow the camera")))
    return when (val r = perms.request(GlassesPermission.CAMERA)) {
      is HwResult.Ok ->
          if (r.value == PermissionState.GRANTED) null
          else com.cardscout.glasses.hardware.HardwareError.PermissionDenied(Capability.CAMERA_PHOTO, "Camera permission denied in Meta AI")
      is HwResult.Err -> r.error
    }
  }

  fun scanFromGlasses(voiceCommand: String? = null) = stackedScan(ScanKind.CARD, voiceCommand)

  /** Deals mode, Shelf: every item on a shelf in one photo, most valuable first (the best one is spoken). */
  fun scanShelfFromGlasses() = dealsScan(shelf = true)

  /** Deals mode: a thrift find (any non-card item) from the glasses, priced from eBay comps on the Spark. */
  fun scanItemFromGlasses() = dealsScan(shelf = false)

  private fun dealsScan(shelf: Boolean) = stackedScan(if (shelf) ScanKind.SHELF else ScanKind.ITEM)

  // ---------------------------------------------------------------------------------------------
  // Stacked scans: shoot, hear "Got it", and scan the next one while the first is still on its way and being priced.
  // Every priced photo is a full-res HIGH still (the camera keeps one photo session open and takes the next shot while
  // earlier photos are still arriving). Results come up one at a time, in the order the photos were taken, and only
  // when the wearer is back on the menu: a new result never covers one being read.

  private enum class ScanKind { CARD, ITEM, SHELF }

  private var scanSeq = 0
  private var nextResult = 1
  private val readyResults = java.util.TreeMap<Int, suspend () -> Unit>()
  private val pricing = java.util.concurrent.atomic.AtomicInteger(0)
  private var shooting = false  // a shutter is pending: one shot at a time

  private fun stackedScan(kind: ScanKind, voiceCommand: String? = null) = viewModelScope.launch {
    if (shooting) return@launch  // the previous shot hasn't fired yet
    val device = glasses.value
    if (device.connection.status.value.phase != LinkPhase.CONNECTED) {
      toast("Glasses not connected")
      return@launch
    }
    ensureCameraPermission()?.let {
      showError("Camera", it.message)
      return@launch
    }
    shooting = true
    val seq = ++scanSeq
    pricing.incrementAndGet()
    val (icon, accent) = if (kind == ScanKind.CARD) "card" to "blue" else "tag" to "green"
    pushHud(HudFormatter.progress("Hold still", icon = icon, accent = accent,
        hint = if (kind == ScanKind.SHELF) "Fit the whole shelf" else "Taking the photo"))
    val shot = kotlinx.coroutines.CompletableDeferred<Unit>()
    viewModelScope.launch {
      val r = capturePhoto(device, still = true, onTaken = { shot.complete(Unit) }, fine = true)
      shot.complete(Unit)
      val show: suspend () -> Unit = when (r) {
        is HwResult.Ok -> {
          _ui.update { it.copy(photo = PhotoPreview(r.value.jpeg, ScanSource.GLASSES)) }
          price(kind, r.value.jpeg, voiceCommand)
        }
        is HwResult.Err -> resultError("Capture failed", r.error.message)
      }
      pricing.decrementAndGet()
      readyResults[seq] = show
      showNextResult()
    }
    shot.await()
    shooting = false
    say("Got it.")
    if (_ui.value.pages.isEmpty()) pushHud(homeWithQueue())  // straight back to the menu: scan the next one
  }

  /** Sends the photo to the Spark and returns how to show the answer when its turn comes. */
  private suspend fun price(kind: ScanKind, jpeg: ByteArray, voiceCommand: String?): suspend () -> Unit {
    val sid = ensureBackendSession()
    return when (kind) {
      ScanKind.CARD -> {
        val s = _ui.value
        when (val r = graph.api.submitScan(ScanUpload(image = jpeg, sessionId = sid, askingPriceUsd = s.askingPrice.toDoubleOrNull(),
            voiceCommand = voiceCommand, source = ScanSource.GLASSES, hint = s.hint.ifBlank { null }, condition = s.condition,
            variant = s.variant))) {
          is ApiResult.Success -> ({ showScan(r.value) })
          else -> resultError("Scan failed", r.errorMessage())
        }
      }
      ScanKind.ITEM, ScanKind.SHELF ->
        when (val r = if (kind == ScanKind.SHELF) graph.api.shelfScan(jpeg, sid) else graph.api.itemScan(jpeg, sid)) {
          is ApiResult.Success -> ({ showLife(r.value.copy(pending = false, id = null)) })
          else -> resultError("Pricing failed", r.errorMessage())
        }
    }
  }

  /** An error takes its turn like a result (a page the wearer dismisses), so it can't be lost under the next one. */
  private fun resultError(title: String, detail: String?): suspend () -> Unit = {
    val hud = HudFormatter.error(title, detail)
    _ui.update { it.copy(pages = listOf(hud), pageIndex = 0, hud = hud, message = "$title: ${detail.orEmpty()}") }
    pushHud(hud)
  }

  /** The next result in shooting order, if it's ready and the wearer is on the menu (not reading another result). */
  private fun showNextResult() = viewModelScope.launch {
    if (_ui.value.pages.isNotEmpty() || shooting) return@launch
    val show = readyResults.remove(nextResult) ?: return@launch  // an earlier scan is still pricing: wait for it
    nextResult++
    show()
  }

  /** The home card, with how many scans are still on their way. */
  private fun homeWithQueue(): HudDisplay {
    val home = HudFormatter.home(_ui.value.mode)
    val n = pricing.get() + readyResults.size
    return if (n > 0) home.copy(lines = home.lines.take(1) + "$n pricing…") else home
  }

  fun scanFromUri(uri: Uri, source: ScanSource = ScanSource.PHONE) = viewModelScope.launch {
    val jpeg = ImageUtils.uriToJpeg(getApplication(), uri)
    if (jpeg == null) {
      toast("Could not read that image")
      return@launch
    }
    upload(jpeg, source, null)
  }

  private suspend fun upload(jpeg: ByteArray, source: ScanSource, voiceCommand: String?) {
    _ui.update { it.copy(photo = PhotoPreview(jpeg, source)) }
    busy("Identifying card…") {
      viewModelScope.launch { pushHud(HudFormatter.progress("Identifying", icon = "card", accent = "blue")) }  // don't hold the upload for the display
      val sessionId = ensureBackendSession()
      val s = _ui.value
      val result =
          graph.api.submitScan(
              ScanUpload(
                  image = jpeg,
                  sessionId = sessionId,
                  askingPriceUsd = s.askingPrice.toDoubleOrNull(),
                  voiceCommand = voiceCommand,
                  source = source,
                  hint = s.hint.ifBlank { null },
                  condition = s.condition,
                  variant = s.variant,
              ),
          )
      when (result) {
        is ApiResult.Success -> showScan(result.value)
        else -> showError("Scan failed", result.errorMessage())
      }
    }
  }

  private suspend fun ensureBackendSession(): String? {
    graph.settings.current().sessionId?.let { return it }
    val label = "Glasses " + LocalDateTime.now().format(DateTimeFormatter.ofPattern("yyyy-MM-dd HH:mm"))
    return when (val r = graph.api.createSession(label)) {
      is ApiResult.Success -> {
        graph.settings.setSession(r.value.id, r.value.label ?: label)
        r.value.id
      }
      else -> {
        log("session create failed: ${r.errorMessage()} — scanning without session")
        null
      }
    }
  }

  fun newBackendSession() = viewModelScope.launch {
    graph.settings.setSession(null, null)
    val id = ensureBackendSession()
    toast(if (id != null) "New session $id" else "Could not create session")
  }

  private suspend fun showScan(scan: ScanResult, switchTab: Boolean = true) {
    val pages = scan.glassesPages.ifEmpty { listOf(HudFormatter.message(scan.card?.name ?: "Scan ${scan.id}", *scan.errors.toTypedArray())) }
    _ui.update { it.copy(scan = scan, pages = pages, lifeId = null, pageIndex = 0, hud = pages.first(), tab = if (switchTab) Tab.RESULT else it.tab) }
    pushHud(pages.first())
    if (switchTab) scan.spoken?.takeIf { it.isNotBlank() }?.let { say(it) }
  }

  private fun showError(title: String, detail: String?) {
    val hud = HudFormatter.error(title, detail)
    _ui.update { it.copy(hud = hud, message = "$title: ${detail.orEmpty()}") }
    viewModelScope.launch { pushHud(hud) }
  }

  fun page(delta: Int) {
    val pages = _ui.value.pages
    if (pages.isEmpty()) {
      // On a home card the two modes sit side by side: swipe right → Deals, left → Everyday.
      val mode = _ui.value.mode
      val target = GlassesMode.entries[(mode.ordinal + delta).coerceIn(0, GlassesMode.entries.lastIndex)]
      if (target != mode) setMode(target)
      return
    }
    val next = (_ui.value.pageIndex + delta).coerceIn(0, pages.lastIndex)
    _ui.update { it.copy(pageIndex = next, hud = pages[next]) }
    viewModelScope.launch { pushHud(pages[next]) }
  }

  // ---------------------------------------------------------------------------------------------
  // Live captions / conversation translation

  private var captionsJob: kotlinx.coroutines.Job? = null

  /**
   * Streams the mic (the glasses' mics over Bluetooth HFP when connected, else the phone's) to the Spark in 1 s
   * chunks of 16 kHz PCM16; each reply is the rolling captions card for the HUD. NOT TESTED ON HARDWARE: HFP audio
   * quality from the glasses and display update rate while streaming.
   */
  @android.annotation.SuppressLint("MissingPermission") // checked below
  fun startCaptions(translateTo: String? = "en") {
    if (captionsJob?.isActive == true) return
    _ui.update { it.copy(pages = emptyList(), lifeId = null) }
    captionsJob = viewModelScope.launch(kotlinx.coroutines.Dispatchers.IO) {
      var streamId: String? = null
      pushHud(HudDisplay(layout = "captions", kicker = "CAPTIONS", icon = "captions", accent = "teal", lines = listOf("Listening…")))
      GlassesLinkService.start(getApplication(), "Live captions on", mic = true)
      try {
        micChunks().collect { chunk ->
          val r = graph.api.captions(streamId, pcmBytes(chunk), translateTo)
          if (r is ApiResult.Success) {
            streamId = r.value.streamId
            r.value.display?.let { pushHud(it) }
          } else {
            log("captions: ${r.errorMessage()}")
          }
        }
      } finally {
        streamId?.let { graph.api.stopCaptions(it) }
        GlassesLinkService.start(getApplication(), if (wantConnected) "Connected to your glasses" else GlassesLinkService.READY)
      }
    }
  }

  /**
   * 1 s chunks of 16 kHz mono PCM. With the glasses connected the phone's input is routed to the glasses' mic over
   * Bluetooth HFP (verified on hardware once the app's Microphone permission was approved in Wearables Developer
   * Center; before that HFP gave digital silence). Meta's toolkit audio stream is used only when [useToolkitMic] is set
   * (it needs separate Audio Streaming approval: on our project the glasses rejected it).
   */
  @android.annotation.SuppressLint("MissingPermission")
  private fun micChunks(chunkMs: Int = 1000): kotlinx.coroutines.flow.Flow<ShortArray> = kotlinx.coroutines.flow.flow {
    val device = glasses.value
    val onGlasses = device.backend == HardwareBackend.META && device.connection.status.value.phase == LinkPhase.CONNECTED
    val glassesMic = if (onGlasses && useToolkitMic) device.audio.openGlassesMic() else null
    if (glassesMic is HwResult.Ok) {
      log("mic: glasses (toolkit audio stream)")
      val buf = ShortArray(16_000)
      var n = 0
      try {
        glassesMic.value.collect { part ->
          var i = 0
          while (i < part.size) {
            val take = minOf(part.size - i, buf.size - n)
            System.arraycopy(part, i, buf, n, take)
            n += take
            i += take
            if (n == buf.size) {
              emit(buf.copyOf())
              n = 0
            }
          }
        }
      } finally {
        device.audio.closeGlassesMic()
      }
      return@flow
    }
    if (glassesMic is HwResult.Err) log("mic: glasses unavailable (${glassesMic.error.message}); using phone mic")
    val app = getApplication<Application>()
    if (app.checkSelfPermission(android.Manifest.permission.RECORD_AUDIO) != android.content.pm.PackageManager.PERMISSION_GRANTED) {
      showError("Mic blocked", "Grant microphone permission")
      return@flow
    }
    val routed = if (onGlasses) device.audio.routeInputToGlasses() else null
    if (routed is HwResult.Ok) {
      log("mic: glasses over Bluetooth (${routed.value.name})")
      kotlinx.coroutines.delay(800)  // let the SCO link come up before recording
    }
    val rate = 16_000
    val minBuf = android.media.AudioRecord.getMinBufferSize(rate, android.media.AudioFormat.CHANNEL_IN_MONO, android.media.AudioFormat.ENCODING_PCM_16BIT)
    val rec = android.media.AudioRecord(android.media.MediaRecorder.AudioSource.VOICE_COMMUNICATION, rate,
        android.media.AudioFormat.CHANNEL_IN_MONO, android.media.AudioFormat.ENCODING_PCM_16BIT, maxOf(minBuf, rate * 2))
    try {
      rec.startRecording()
      while (true) {
        val chunk = ShortArray(rate * chunkMs / 1000)
        var n = 0
        while (n < chunk.size) {
          val got = rec.read(chunk, n, chunk.size - n)
          if (got <= 0) break
          n += got
        }
        emit(if (n == chunk.size) chunk else chunk.copyOf(n))
      }
    } finally {
      runCatching { rec.stop() }
      rec.release()
      if (routed is HwResult.Ok) device.audio.releaseRoute()
    }
  }

  /** Meta's toolkit audio stream instead of Bluetooth HFP (needs Audio Streaming approval for the app). */
  private val useToolkitMic = false

  private fun pcmBytes(chunk: ShortArray): ByteArray {
    val bytes = java.nio.ByteBuffer.allocate(chunk.size * 2).order(java.nio.ByteOrder.LITTLE_ENDIAN)
    for (v in chunk) bytes.putShort(v)
    return bytes.array()
  }

  /**
   * Ask by voice from the glasses: record from the glasses mic until you pause (or 8 s), let the Spark's Whisper
   * transcribe it, then handle it like any spoken command ("what's this", "deals mode", a question...).
   */
  fun askByVoice() = viewModelScope.launch(kotlinx.coroutines.Dispatchers.IO) {
    if (_ui.value.busy != null || captionsJob?.isActive == true) return@launch
    pushHud(HudDisplay(layout = "message", kicker = "LISTENING", icon = "spark", accent = "violet", headline = "Listening…",
        lines = listOf("Ask anything, or say a command")))
    val utterance = java.io.ByteArrayOutputStream()
    var heard = false
    var quiet = 0
    var seconds = 0
    kotlinx.coroutines.withTimeoutOrNull(12_000) {
      micChunks().takeWhile { seconds < 8 && !(heard && quiet >= 1) }.collect { chunk ->
        seconds++
        var sum = 0.0
        for (v in chunk) sum += (v / 32768.0) * (v / 32768.0)
        val loud = kotlin.math.sqrt(sum / chunk.size.coerceAtLeast(1)) > 0.01
        if (loud) { heard = true; quiet = 0 } else if (heard) quiet++
        utterance.write(pcmBytes(chunk))
      }
    }
    if (!heard) {
      pushHud(HudFormatter.home(_ui.value.mode))
      return@launch
    }
    viewModelScope.launch { pushHud(HudFormatter.progress("Thinking")) }  // don't hold the upload for the display
    // One request with the whole utterance and final=true: the Spark's Whisper commits it as one line.
    val r = graph.api.captions(null, utterance.toByteArray(), null, final = true)
    val said = (r as? ApiResult.Success)?.value?.committed?.joinToString(" ") { it.text }?.trim()
    (r as? ApiResult.Success)?.value?.streamId?.let { graph.api.stopCaptions(it) }
    if (said.isNullOrBlank()) {
      showError("Didn't catch that", "Try again")
      return@launch
    }
    log("heard: $said")
    _ui.update { it.copy(voiceTranscript = said) }
    handleVoice(said)
  }

  fun stopCaptions() {
    captionsJob?.cancel()
    captionsJob = null
    val home = HudFormatter.home(_ui.value.mode)
    _ui.update { it.copy(pages = emptyList(), hud = home) }
    viewModelScope.launch { pushHud(home) }
  }

  fun dismiss() {
    if (captionsJob?.isActive == true) {
      stopCaptions()
      return
    }
    speaker.stop()
    val home = homeWithQueue()
    _ui.update { it.copy(pages = emptyList(), lifeId = null, hud = home, tab = if (it.tab == Tab.RESULT) Tab.SCAN else it.tab) }
    viewModelScope.launch {
      pushHud(home)
      showNextResult()  // back on the menu: the next stacked result, if one is waiting
    }
    // the camera stays on for the next look (saves ~1.3 s); it goes off a minute after the last photo
  }

  fun setMode(mode: GlassesMode) {
    speaker.stop()
    val home = HudFormatter.home(mode)
    _ui.update { it.copy(mode = mode, pages = emptyList(), lifeId = null, hud = home) }
    viewModelScope.launch {
      graph.settings.setMode(mode.wire)
      pushHud(home)
    }
  }

  // ---------------------------------------------------------------------------------------------
  // Everyday mode (Scout)

  /** Pinch in Everyday mode: photo from the glasses, then "what's this?" (or the question just asked). */
  fun lookFromGlasses(question: String = "", launch: Boolean = false) = viewModelScope.launch {
    if (_ui.value.busy != null) return@launch
    val device = glasses.value
    if (device.connection.status.value.phase != LinkPhase.CONNECTED) {
      toast("Glasses not connected")
      return@launch
    }
    var jpeg: ByteArray? = null
    var spoken: String? = null
    busy("Looking…") {
      // One pinch does it all: an optional spoken question ("how old is it?", "translate this"), then the photo;
      // staying quiet means "what's this?". Listen first, then shoot: verified on hardware (Dec 2) that the glasses'
      // mic (Bluetooth audio) running during the photo overloaded the link and lost the answer card.
      pushHud(if (launch) HudFormatter.LAUNCH
          else HudFormatter.progress("Looking", icon = "eye", hint = "Ask, or stay quiet"))
      if (launch) resendSoon()
      ensureCameraPermission()?.let {
        showError("Camera", it.message)
        return@launch
      }
      if (question.isBlank()) cameraOffForMic()
      spoken = if (question.isBlank()) kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.IO) { listenForQuestion() } else null
      when (val r = capturePhoto(device)) {
        is HwResult.Ok -> jpeg = r.value.jpeg
        is HwResult.Err -> {
          log("capture failed: ${r.error.message}")
          pushHud(HudFormatter.home(_ui.value.mode))  // quietly back to the home card, no error screen
          return@launch
        }
      }
    }
    spoken?.let { said -> log("heard: $said"); _ui.update { it.copy(voiceTranscript = said) } }
    if (launch && spoken == null) {
      setMode(_ui.value.mode)  // opened CardScout and said nothing: just the home card
      return@launch
    }
    // Commands said after the pinch ("deals mode", "captions on", "list it", "help") go to the voice handler;
    // everything else is a question about (or alongside) the photo.
    // "scan cards" / "scan for deals": switch mode and scan (a new photo, framed for that job)
    val said = spoken?.lowercase()
    if (said != null && said.contains("scan")) scanTarget(said)?.let { scanIn(it); return@launch }
    if (launch && _ui.value.mode != GlassesMode.LIFE) {  // a question: the answer belongs to Everyday
      _ui.update { it.copy(mode = GlassesMode.LIFE) }
      graph.settings.setMode(GlassesMode.LIFE.wire)
    }
    if (said != null && COMMAND_RE.containsMatchIn(said)) {
      handleVoice(spoken)
      return@launch
    }
    jpeg?.let { ask(spoken ?: question, it) }
  }

  private val COMMAND_RE = Regex(
      "\\b(?:deals?|cards?|card scan(?:ning)?|scan(?:ning)?|ebay|everyday|life|normal|scout) mode\\b|\\bswitch (?:to |modes?)" +
          "|\\b(?:live )?captions?\\b|\\bsubtitles?\\b|\\btranslate (?:this |the )?conversation|\\btranslate to \\w+|\\bstop captions" +
          "|\\b(?:list it|approve|cancel|my listings|any offers|help)\\b")

  /**
   * Listen on the glasses mic for a short spoken question: give up after 2.5 s of silence, otherwise stop 1 s after
   * the speaker pauses (max 6 s). Transcribed by the Spark's Whisper. Null when nothing was said.
   */
  // ---------------------------------------------------------------------------------------------
  // Claude mode: a continuous conversation with Opus (via the Spark's Claude CLI on the subscription)

  /**
   * One message to Claude: listen (longer than a quick question: up to 30 s, sent 1.5 s after you pause), take a photo
   * after listening if [photo] (the mic's Bluetooth route must settle before the camera starts), send, then show and
   * narrate the reply as soon as it comes back.
   */
  fun chatTurn(photo: Boolean) = viewModelScope.launch {
    if (_ui.value.busy != null) return@launch
    val device = glasses.value
    val onGlasses = device.connection.status.value.phase == LinkPhase.CONNECTED
    var said: String? = null
    var jpeg: ByteArray? = null
    busy("Listening…") {
      pushHud(HudFormatter.progress("Listening", icon = "mic", accent = "teal", hint = if (photo) "Then I'll take a photo" else "Pause when you're done"))
      speaker.stop()  // a reply while Claude is still being read out: stop reading, listen
      cameraOffForMic()
      said = kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.IO) { listenForQuestion(maxHalfSeconds = 60, startHalfSeconds = 8, pauseHalfSeconds = 3) }
      if (photo && onGlasses) {
        ensureCameraPermission()?.let { showError("Camera", it.message); return@launch }
        pushHud(HudFormatter.progress("Capturing", icon = "brain", accent = "teal", hint = "Hold still"))
        when (val r = capturePhoto(device)) {
          is HwResult.Ok -> jpeg = r.value.jpeg
          is HwResult.Err -> log("chat photo failed: ${r.error.message}")
        }
      }
    }
    val text = said.orEmpty()
    if (text.isBlank() && jpeg == null) {
      pushHud(_ui.value.pages.getOrNull(_ui.value.pageIndex) ?: HudFormatter.home(_ui.value.mode))
      return@launch
    }
    log("to Claude: $text" + if (jpeg != null) " (+photo)" else "")
    _ui.update { it.copy(voiceTranscript = text) }
    viewModelScope.launch { pushHud(HudFormatter.progress("Thinking", icon = "brain", accent = "teal")) }
    when (val r = graph.api.chat(text, jpeg)) {
      is ApiResult.Success -> showChat(r.value)
      else -> showError("Claude failed", r.errorMessage())
    }
  }

  /** Show a Claude reply; while it's pending, poll (Opus with web search can take ~10-60 s) and narrate on arrival. */
  private suspend fun showChat(a: LifeAnswer) {
    val id = a.id
    if (a.pending && id != null) {
      _ui.update { it.copy(lifeId = id) }
      repeat(120) {
        delay(1500)
        if (_ui.value.lifeId != id) return  // the wearer moved on
        val r = graph.api.getChat(id)
        if (r is ApiResult.Success && !r.value.pending) {
          showChat(r.value)
          return
        }
      }
      showError("Claude is slow", "Try again")
      return
    }
    val pages = a.pages.ifEmpty { listOf(HudFormatter.message("No answer")) }
    _ui.update { it.copy(pages = pages, lifeId = null, pageIndex = 0, hud = pages.first()) }
    pushHud(pages.first())
    a.spoken?.takeIf { it.isNotBlank() }?.let { say(it) }  // narrated as soon as it comes back
  }

  private suspend fun listenForQuestion(maxHalfSeconds: Int = 12, startHalfSeconds: Int = 3, pauseHalfSeconds: Int = 2): String? {
    val utterance = java.io.ByteArrayOutputStream()
    var heard = false
    var quiet = 0
    var seconds = 0
    kotlinx.coroutines.withTimeoutOrNull(maxHalfSeconds * 500L + 3_000) {
      // defaults: silence gives up after 1.5 s (3 x 500 ms); speech stops 1 s after the speaker pauses
      micChunks(chunkMs = 500).takeWhile {
        seconds < maxHalfSeconds && !(heard && quiet >= pauseHalfSeconds) && !(!heard && seconds >= startHalfSeconds)
      }.collect { chunk ->
        seconds++
        var sum = 0.0
        for (v in chunk) sum += (v / 32768.0) * (v / 32768.0)
        val loud = kotlin.math.sqrt(sum / chunk.size.coerceAtLeast(1)) > 0.01
        if (loud) { heard = true; quiet = 0 } else if (heard) quiet++
        utterance.write(pcmBytes(chunk))
      }
    }
    if (!heard) return null
    val r = graph.api.captions(null, utterance.toByteArray(), null, final = true)
    (r as? ApiResult.Success)?.value?.streamId?.let { graph.api.stopCaptions(it) }
    return (r as? ApiResult.Success)?.value?.committed?.joinToString(" ") { it.text }?.trim()?.takeIf { it.isNotBlank() }
  }

  fun ask(text: String, jpeg: ByteArray? = null) = viewModelScope.launch {
    busy("Asking Scout…") {
      viewModelScope.launch { pushHud(HudFormatter.progress("Thinking")) }  // don't hold the upload for the display
      val r = graph.api.life(text, jpeg, ensureBackendSession())
      when (r) {
        is ApiResult.Success -> showLife(r.value)
        else -> showError("Scout failed", r.errorMessage())
      }
    }
  }

  private suspend fun showLife(a: LifeAnswer) {
    val pages = a.pages.ifEmpty { listOf(HudFormatter.message("No answer")) }
    _ui.update { it.copy(pages = pages, lifeId = a.id, pageIndex = 0, hud = pages.first()) }
    pushHud(pages.first())
    a.spoken?.takeIf { it.isNotBlank() }?.let { say(it) }
    val id = a.id
    if (a.pending && id != null) {
      viewModelScope.launch {
        repeat(45) {
          delay(1000)
          if (_ui.value.lifeId != id) return@launch  // a newer answer is on the HUD
          val r = graph.api.getLife(id)
          if (r is ApiResult.Success && !r.value.pending) {
            showLife(r.value)
            return@launch
          }
        }
      }
    }
  }

  /** Sends to the glasses display when connected; the phone preview always shows `ui.hud`. */
  private suspend fun pushHud(hud: HudDisplay) {
    _ui.update { it.copy(hud = hud) }
    val device = glasses.value
    if (device.connection.status.value.phase != LinkPhase.CONNECTED) {
      _ui.update { it.copy(glassesHudStatus = "Phone preview only (glasses not connected)") }
      return
    }
    val r = withTimeoutOrNull(20_000) { device.display.render(hud, buttonsFor(hud)) }
    if (r is HwResult.Ok && hud.layoutValue != HudLayout.PROGRESS) awaitingResultUntil = 0L  // the result made it
    if (r !is HwResult.Ok && ownDrop() && recoverJob?.isActive != true) {
      log("card didn't reach the glasses while a result was due; recovering")
      recoverJob = recover()
    }
    _ui.update {
      it.copy(
          glassesHudStatus =
              when (r) {
                null -> "Glasses display: timed out"
                is HwResult.Ok -> "Shown on glasses (${device.backend.label})"
                is HwResult.Err -> "Glasses display: ${r.error.message}"
              },
      )
    }
  }

  private fun onAction(action: AppAction) {
    when (action) {
      AppAction.SCAN -> when (_ui.value.mode) {
        GlassesMode.LIFE -> lookFromGlasses()
        GlassesMode.CARDS -> scanFromGlasses()
        GlassesMode.ITEMS -> scanItemFromGlasses()
        GlassesMode.CHAT -> chatTurn(photo = false)
      }
      AppAction.VOICE -> if (glasses.value.backend == HardwareBackend.META) askByVoice() else voice()
      AppAction.DISMISS -> dismiss()
      // swipes move the highlight between buttons; paging and mode switching are buttons ([Next], [Deals])
      AppAction.NEXT_PAGE -> moveFocus(+1)
      AppAction.PREVIOUS_PAGE -> moveFocus(-1)
    }
  }

  // ---------------------------------------------------------------------------------------------
  // Voice

  fun voice() = viewModelScope.launch {
    if (_ui.value.busy != null) return@launch
    val device = glasses.value
    val speech = graph.speechFor(device)
    var text: String? = null
    busy("Listening… (${speech.description})") {
      pushHud(HudFormatter.progress("Listening", icon = "mic"))
      // Best effort: route the phone's input to the glasses mic (HFP) for real glasses.
      val routed = if (device.backend == HardwareBackend.META && device.connection.status.value.phase == LinkPhase.CONNECTED) device.audio.routeInputToGlasses() else null
      if (routed is HwResult.Err) log("mic route: ${routed.error.message} (using phone mic)")
      val result = speech.listenOnce()
      if (routed is HwResult.Ok) device.audio.releaseRoute()
      when (result) {
        is SpeechResult.Text -> text = result.text
        SpeechResult.NoMatch -> showError("Didn't catch that", "Try again")
        is SpeechResult.Error -> showError("Voice error", result.message)
      }
    }
    val spoken = text ?: return@launch
    _ui.update { it.copy(voiceTranscript = spoken) }
    handleVoice(spoken)
  }

  fun handleVoice(spoken: String) = viewModelScope.launch {
    val sessionId = ensureBackendSession()
    val r = graph.api.voice(spoken, sessionId, _ui.value.scan?.id, _ui.value.mode)
    if (r !is ApiResult.Success) {
      showError("Voice failed", r.errorMessage())
      return@launch
    }
    val voice = r.value
    voice.askingPrice?.let { price -> _ui.update { it.copy(askingPrice = com.cardscout.glasses.api.OkHttpCardScoutApi.formatPrice(price)) } }
    val mode = GlassesMode.parse(voice.mode)
    when {
      voice.intent == "captions_start" -> startCaptions(voice.life?.translateTo ?: "en")
      voice.intent == "captions_stop" -> stopCaptions()
      voice.intent == "set_mode" && mode != null -> {
        setMode(mode)
        voice.reply?.let { say(it) }
      }
      voice.life != null && voice.life!!.kind in setOf("single", "item", "multi") ->
          voice.life!!.pages.takeIf { it.isNotEmpty() }?.let { pages ->
            _ui.update { it.copy(pages = pages, lifeId = null, pageIndex = 0, hud = pages.first()) }
            pushHud(pages.first())
            voice.life!!.spoken?.takeIf { it.isNotBlank() }?.let { say(it) }
          }
      !voice.glancePages.isNullOrEmpty() -> {  // e.g. the listing preview (APPROVE gate)
        val pages = voice.glancePages!!
        _ui.update { it.copy(pages = pages, lifeId = null, pageIndex = 0, hud = pages.first()) }
        pushHud(pages.first())
        voice.reply?.takeIf { it.isNotBlank() }?.let { say(it) }
      }
      voice.life != null -> showLife(voice.life!!)
      voice.scan != null -> showScan(voice.scan!!)
      voice.intentValue == VoiceIntent.SCAN -> scanFromGlasses(voiceCommand = spoken)
      voice.intentValue == VoiceIntent.NEXT_PAGE -> page(+1)
      voice.intentValue == VoiceIntent.REPEAT -> pushHud(_ui.value.hud)
      voice.intentValue == VoiceIntent.HISTORY -> {
        select(Tab.HISTORY)
        refreshHistory()
        voice.display?.let { pushHud(it) }
      }
      // set_asking_price / help / unknown: show whatever the backend wants on the HUD.
      else -> voice.display?.let { pushHud(it) }
    }
  }

  // ---------------------------------------------------------------------------------------------
  // History / backend

  fun setHistoryThisSessionOnly(v: Boolean) {
    _ui.update { it.copy(historyThisSessionOnly = v) }
    refreshHistory()
  }

  fun refreshHistory() = viewModelScope.launch {
    _ui.update { it.copy(historyLoading = true, historyError = null) }
    val sessionId = if (_ui.value.historyThisSessionOnly) graph.settings.current().sessionId else null
    val r = graph.api.listScans(sessionId = sessionId, limit = 50)
    _ui.update {
      when (r) {
        is ApiResult.Success -> it.copy(history = r.value, historyLoading = false)
        else -> it.copy(historyLoading = false, historyError = r.errorMessage())
      }
    }
  }

  fun openScan(id: String) = viewModelScope.launch {
    busy("Loading scan…") {
      when (val r = graph.api.getScan(id)) {
        is ApiResult.Success -> {
          val image = (graph.api.getScanImage(id) as? ApiResult.Success)?.value
          _ui.update { it.copy(photo = image?.let { bytes -> PhotoPreview(bytes, ScanSource.PHONE) }) }
          showScan(r.value)
        }
        else -> toast(r.errorMessage() ?: "Failed")
      }
    }
  }

  fun saveBackend(baseUrl: String, token: String) = viewModelScope.launch {
    graph.settings.setBackend(baseUrl, token)
    toast("Saved")
  }

  fun checkBackend() = viewModelScope.launch {
    _ui.update { it.copy(backendStatus = "Checking…") }
    val r = graph.api.health()
    _ui.update {
      it.copy(
          backendStatus =
              when (r) {
                is ApiResult.Success -> if (r.value.isOk) "✔ Backend OK ${r.value.raw}" else "⚠ status=${r.value.status}"
                else -> "✖ ${r.errorMessage()}"
              },
      )
    }
  }

  fun setPhoneSpeechWithSimulator(v: Boolean) = viewModelScope.launch { graph.settings.setPhoneSpeechWithSimulator(v) }

  private fun HwResult<PermissionState>.describe(): String =
      when (this) {
        is HwResult.Ok -> value.name
        is HwResult.Err -> "error: ${error.message}"
      }

  private fun describe(e: GlassesInputEvent): String =
      when (e) {
        is GlassesInputEvent.Nav -> "Nav ${e.direction} from ${e.origin}"
        is GlassesInputEvent.Select -> "Select from ${e.origin}"
        is GlassesInputEvent.Back -> "Back from ${e.origin}"
        is GlassesInputEvent.ActionButton -> "Action button"
        is GlassesInputEvent.Capture -> "Capture ${e.press}"
        is GlassesInputEvent.Drag -> "Drag ${e.phase} (${e.dx}, ${e.dy})"
      }
}

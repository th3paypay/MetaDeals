package com.cardscout.glasses.hardware.mock

import com.cardscout.glasses.api.ScanSource
import com.cardscout.glasses.hardware.AudioIO
import com.cardscout.glasses.hardware.AudioLevel
import com.cardscout.glasses.hardware.AudioRoute
import com.cardscout.glasses.hardware.CameraCapture
import com.cardscout.glasses.hardware.CameraStream
import com.cardscout.glasses.hardware.Capability
import com.cardscout.glasses.hardware.CapabilitySupport
import com.cardscout.glasses.hardware.CapturedPhoto
import com.cardscout.glasses.hardware.ConnectionManager
import com.cardscout.glasses.hardware.ConnectionStatus
import com.cardscout.glasses.hardware.DeviceStatus
import com.cardscout.glasses.hardware.DeviceStatusSnapshot
import com.cardscout.glasses.hardware.DisplayRenderer
import com.cardscout.glasses.hardware.GlassesDevice
import com.cardscout.glasses.hardware.GlassesInputEvent
import com.cardscout.glasses.hardware.GlassesPermission
import com.cardscout.glasses.hardware.HardwareBackend
import com.cardscout.glasses.hardware.HardwareError
import com.cardscout.glasses.hardware.HwResult
import com.cardscout.glasses.hardware.InputPhase
import com.cardscout.glasses.hardware.LinkPhase
import com.cardscout.glasses.hardware.NeuralBandInput
import com.cardscout.glasses.hardware.PermissionState
import com.cardscout.glasses.hardware.PermissionsManager
import com.cardscout.glasses.hardware.StreamFrame
import com.cardscout.glasses.hardware.StreamPhase
import com.cardscout.glasses.hud.HudFormatter
import com.cardscout.glasses.model.HudDisplay
import kotlin.math.PI
import kotlin.math.abs
import kotlin.math.log10
import kotlin.math.sin
import kotlin.math.sqrt
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asSharedFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

/** Builds a fully simulated [GlassesDevice]. */
object MockGlassesFactory {
  fun create(world: MockGlassesWorld): GlassesDevice {
    val stream = MockCameraStream(world)
    val input = MockNeuralBandInput(world)
    return GlassesDevice(
        backend = HardwareBackend.MOCK,
        connection = MockConnectionManager(world),
        permissions = MockPermissionsManager(world),
        camera = MockCameraCapture(world),
        stream = stream,
        audio = MockAudioIO(world),
        display = MockDisplayRenderer(world),
        input = input,
        status = MockDeviceStatus(world),
        simulator = world,
        // The coroutine scope belongs to the caller; closing only drops the simulated link.
        onClose = { world.simulateDisconnect("Closed") },
    )
  }
}

private fun MockGlassesWorld.guard(capability: Capability, requireConnection: Boolean = true): HardwareError? {
  takeFault(capability)?.let { return it }
  if (requireConnection && !isConnected) return HardwareError.NotConnected(capability, "Simulated glasses are not connected")
  return null
}

class MockConnectionManager(private val world: MockGlassesWorld) : ConnectionManager {
  override val support = CapabilitySupport.SIMULATED
  override val status: StateFlow<ConnectionStatus> = world.connectionStatus

  override suspend fun connect(): HwResult<Unit> {
    world.guard(capability, requireConnection = false)?.let {
      world.connection.value = ConnectionStatus(LinkPhase.FAILED, detail = it.message)
      return HwResult.Err(it)
    }
    if (world.isConnected) return HwResult.Ok(Unit)
    if (!world.registered) {
      world.connection.value = ConnectionStatus(LinkPhase.REGISTERING, detail = "Simulating Meta AI app approval")
      delay(world.config.registrationDelayMs)
      world.registered = true
    }
    world.connection.value = ConnectionStatus(LinkPhase.CONNECTING, detail = "Opening simulated session")
    delay(world.config.connectDelayMs)
    val name = world.status.value?.name ?: "Simulated glasses"
    world.connection.value = ConnectionStatus(LinkPhase.CONNECTED, deviceName = name, detail = "Simulated session started")
    world.status.update { it?.copy(linked = true) }
    return HwResult.Ok(Unit)
  }

  override suspend fun disconnect() {
    world.simulateDisconnect("Disconnected by app")
  }
}

class MockPermissionsManager(private val world: MockGlassesWorld) : PermissionsManager {
  override val support = CapabilitySupport.SIMULATED

  override suspend fun check(permission: GlassesPermission): HwResult<PermissionState> {
    world.guard(capability, requireConnection = false)?.let { return HwResult.Err(it) }
    return HwResult.Ok(world.permissionStates.value.getValue(permission))
  }

  override suspend fun request(permission: GlassesPermission): HwResult<PermissionState> {
    world.guard(capability, requireConnection = false)?.let { return HwResult.Err(it) }
    if (!world.registered) {
      // Mirrors the DAT docs: "Without registration, permission requests fail."
      return HwResult.Err(HardwareError.PermissionDenied(capability, "App is not registered with the (simulated) Meta AI app"))
    }
    val outcome = world.permissionRequestOutcome
    world.permissionStates.update { it + (permission to outcome) }
    return HwResult.Ok(outcome)
  }
}

class MockCameraCapture(private val world: MockGlassesWorld) : CameraCapture {
  override val support = CapabilitySupport.SIMULATED

  override suspend fun capturePhoto(): HwResult<CapturedPhoto> {
    world.guard(capability)?.let { return HwResult.Err(it) }
    if (world.permissionStates.value[GlassesPermission.CAMERA] != PermissionState.GRANTED) {
      return HwResult.Err(HardwareError.PermissionDenied(capability, "Camera permission not granted on the glasses"))
    }
    delay(world.config.captureDelayMs)
    if (!world.isConnected) return HwResult.Err(HardwareError.NotConnected(capability, "Disconnected during capture"))
    world.drainBattery(1)
    val custom = world.nextPhoto
    return HwResult.Ok(
        CapturedPhoto(
            jpeg = custom ?: SampleImages.sampleCardJpeg(),
            width = if (custom == null) SampleImages.SAMPLE_WIDTH else null,
            height = if (custom == null) SampleImages.SAMPLE_HEIGHT else null,
            source = ScanSource.SIMULATOR,
            capturedAtEpochMs = world.clock(),
        ),
    )
  }
}

class MockCameraStream(private val world: MockGlassesWorld) : CameraStream {
  override val support = CapabilitySupport.SIMULATED
  private val _phase = MutableStateFlow(StreamPhase.STOPPED)
  override val phase: StateFlow<StreamPhase> = _phase.asStateFlow()
  private val _frames = MutableSharedFlow<StreamFrame>(extraBufferCapacity = 32)
  override val frames: SharedFlow<StreamFrame> = _frames.asSharedFlow()
  private var job: Job? = null

  override suspend fun start(): HwResult<Unit> {
    world.guard(capability)?.let {
      _phase.value = StreamPhase.FAILED
      return HwResult.Err(it)
    }
    if (world.permissionStates.value[GlassesPermission.CAMERA] != PermissionState.GRANTED) {
      return HwResult.Err(HardwareError.PermissionDenied(capability, "Camera permission not granted on the glasses"))
    }
    if (job?.isActive == true) return HwResult.Ok(Unit)
    _phase.value = StreamPhase.STARTING
    job =
        world.scope.launch {
          var pts = 0L
          _phase.value = StreamPhase.STREAMING
          while (isActive) {
            if (!world.isConnected) {
              _phase.value = StreamPhase.STOPPED
              break
            }
            // LOW quality in DAT is 360x640 (camera-streaming skill table).
            _frames.emit(StreamFrame(360, 640, pts, 360 * 640 * 3 / 2, compressed = false))
            pts += world.config.frameIntervalMs * 1000
            delay(world.config.frameIntervalMs)
          }
        }
    return HwResult.Ok(Unit)
  }

  override suspend fun stop() {
    job?.cancel()
    job = null
    _phase.value = StreamPhase.STOPPED
  }
}

class MockAudioIO(private val world: MockGlassesWorld) : AudioIO {
  override val support = CapabilitySupport.SIMULATED
  override suspend fun routeInputToGlasses(): HwResult<AudioRoute> {
    world.guard(capability)?.let { return HwResult.Err(it) }
    return HwResult.Ok(ROUTE)
  }

  override suspend fun releaseRoute() = Unit

  override suspend fun measureInputLevel(durationMs: Long): HwResult<AudioLevel> {
    world.guard(capability)?.let { return HwResult.Err(it) }
    if (world.permissionStates.value[GlassesPermission.MICROPHONE] == PermissionState.DENIED) {
      return HwResult.Err(HardwareError.PermissionDenied(capability, "Microphone permission denied"))
    }
    delay(durationMs)
    // Deterministic synthetic "speech": 220 Hz sine at amplitude 0.25, 16 kHz.
    val sampleRate = 16_000
    val n = (sampleRate * durationMs / 1000).toInt().coerceAtLeast(1)
    var sumSq = 0.0
    var peak = 0.0
    for (i in 0 until n) {
      val s = 0.25 * sin(2 * PI * 220.0 * i / sampleRate)
      sumSq += s * s
      peak = maxOf(peak, abs(s))
    }
    val rms = sqrt(sumSq / n)
    return HwResult.Ok(AudioLevel(20 * log10(rms.coerceAtLeast(1e-9)), peak, ROUTE, sampleRate, durationMs))
  }

  companion object {
    val ROUTE = AudioRoute("Simulated glasses mic (Bluetooth HFP)", isGlasses = true)
  }
}

class MockDisplayRenderer(private val world: MockGlassesWorld) : DisplayRenderer {
  override val support = CapabilitySupport.SIMULATED
  private val _last = MutableStateFlow<HudDisplay?>(null)
  override val lastRendered: StateFlow<HudDisplay?> = _last.asStateFlow()

  /** Every payload rendered so far (newest last); handy for tests. */
  val history = mutableListOf<HudDisplay>()
  private val _clicks = kotlinx.coroutines.flow.MutableSharedFlow<String>(extraBufferCapacity = 8)
  override val clicks: kotlinx.coroutines.flow.SharedFlow<String> = _clicks

  /** Buttons on the last rendered card; [click] simulates a pinch on one of them. */
  var lastButtons: List<com.cardscout.glasses.hardware.HudButton> = emptyList()
    private set

  fun click(id: String) = _clicks.tryEmit(id)

  override suspend fun render(display: HudDisplay, buttons: List<com.cardscout.glasses.hardware.HudButton>): HwResult<Unit> {
    lastButtons = buttons
    world.guard(capability)?.let { return HwResult.Err(it) }
    delay(world.config.displayDelayMs)
    val normalized = HudFormatter.normalize(display)
    synchronized(history) { history += normalized }
    _last.value = normalized
    return HwResult.Ok(Unit)
  }

  override suspend fun clear(): HwResult<Unit> {
    world.guard(capability)?.let { return HwResult.Err(it) }
    _last.value = null
    return HwResult.Ok(Unit)
  }
}

class MockNeuralBandInput(private val world: MockGlassesWorld) : NeuralBandInput {
  override val support = CapabilitySupport.SIMULATED
  override val phase: StateFlow<InputPhase> = world.inputPhase.asStateFlow()
  override val events: SharedFlow<GlassesInputEvent> = world.inputEvents.asSharedFlow()

  override suspend fun start(): HwResult<Unit> {
    world.guard(capability)?.let {
      world.inputPhase.value = InputPhase.FAILED
      return HwResult.Err(it)
    }
    if (world.inputPhase.value == InputPhase.ACTIVE) return HwResult.Ok(Unit)
    world.inputPhase.value = InputPhase.ACTIVATING
    delay(world.config.inputActivationDelayMs)
    if (!world.isConnected) {
      world.inputPhase.value = InputPhase.INACTIVE
      return HwResult.Err(HardwareError.NotConnected(capability))
    }
    world.inputPhase.value = InputPhase.ACTIVE
    return HwResult.Ok(Unit)
  }

  override suspend fun stop() {
    world.inputPhase.value = InputPhase.INACTIVE
  }

  /** Suspends until the input capability is ACTIVE (test helper). */
  suspend fun awaitActive() {
    world.inputPhase.first { it == InputPhase.ACTIVE }
  }
}

class MockDeviceStatus(world: MockGlassesWorld) : DeviceStatus {
  override val support = CapabilitySupport.SIMULATED
  override val snapshot: StateFlow<DeviceStatusSnapshot?> = world.status.asStateFlow()
}

/** The bundled sample image returned by the simulated camera. */
object SampleImages {
  const val SAMPLE_WIDTH = 630
  const val SAMPLE_HEIGHT = 880
  private const val RESOURCE = "/com/cardscout/glasses/mock/sample_card.jpg"

  private val cached: ByteArray by lazy {
    requireNotNull(SampleImages::class.java.getResourceAsStream(RESOURCE)) { "Missing $RESOURCE" }.use { it.readBytes() }
  }

  fun sampleCardJpeg(): ByteArray = cached.copyOf()
}


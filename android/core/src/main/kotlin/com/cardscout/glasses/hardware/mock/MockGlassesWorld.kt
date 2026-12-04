package com.cardscout.glasses.hardware.mock

import com.cardscout.glasses.hardware.Capability
import com.cardscout.glasses.hardware.CapturePress
import com.cardscout.glasses.hardware.ConnectionStatus
import com.cardscout.glasses.hardware.DeviceStatusSnapshot
import com.cardscout.glasses.hardware.GlassesInputEvent
import com.cardscout.glasses.hardware.GlassesPermission
import com.cardscout.glasses.hardware.HardwareError
import com.cardscout.glasses.hardware.InputOrigin
import com.cardscout.glasses.hardware.InputPhase
import com.cardscout.glasses.hardware.LinkPhase
import com.cardscout.glasses.hardware.NavDir
import com.cardscout.glasses.hardware.PermissionState
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update

/** Timing knobs for the simulated device. Set delays to 0 in unit tests if you like. */
data class MockConfig(
    val registrationDelayMs: Long = 600,
    val connectDelayMs: Long = 500,
    val captureDelayMs: Long = 700,
    val frameIntervalMs: Long = 143, // ~7 fps, like the DAT LOW/7fps stream config
    val inputActivationDelayMs: Long = 200,
    val displayDelayMs: Long = 120,
    val initiallyRegistered: Boolean = false,
    val initialBatteryPercent: Int = 87,
)

/**
 * Shared state of one simulated pair of Meta Ray-Ban Display glasses + Neural Band.
 *
 * All mock components read and mutate this object, so e.g. dropping the connection makes the
 * camera fail and stops the stream. It also hosts fault injection for tests and the debug UI.
 */
class MockGlassesWorld(
    val scope: CoroutineScope,
    val config: MockConfig = MockConfig(),
    val clock: () -> Long = System::currentTimeMillis,
) {
  // ---- connection / registration --------------------------------------------------------------
  internal val connection = MutableStateFlow(ConnectionStatus(LinkPhase.DISCONNECTED, detail = "Simulated device idle"))
  val connectionStatus: StateFlow<ConnectionStatus> = connection.asStateFlow()

  @Volatile var registered: Boolean = config.initiallyRegistered
    internal set

  val isConnected: Boolean get() = connection.value.phase == LinkPhase.CONNECTED

  // ---- device status --------------------------------------------------------------------------
  internal val status =
      MutableStateFlow<DeviceStatusSnapshot?>(
          DeviceStatusSnapshot(
              name = "Simulated Ray-Ban Display",
              model = "META_RAYBAN_DISPLAY (mock)",
              linked = false,
              batteryPercent = config.initialBatteryPercent,
              charging = false,
              worn = true,
              hingeOpen = true,
              thermal = "NONE",
              displayCapable = true,
              firmware = "mock-1.0",
              compatibility = "COMPATIBLE",
          ),
      )

  // ---- permissions ----------------------------------------------------------------------------
  internal val permissionStates =
      MutableStateFlow(GlassesPermission.entries.associateWith { PermissionState.UNKNOWN })

  /** What a permission request resolves to (simulates the user tapping Allow / Deny). */
  @Volatile var permissionRequestOutcome: PermissionState = PermissionState.GRANTED

  // ---- camera ---------------------------------------------------------------------------------
  @Volatile internal var nextPhoto: ByteArray? = null

  /** Replace the JPEG returned by the next captures (null = bundled sample card). */
  fun setPhoto(jpeg: ByteArray?) {
    nextPhoto = jpeg
  }

  // ---- inputs ---------------------------------------------------------------------------------
  internal val inputPhase = MutableStateFlow(InputPhase.INACTIVE)
  internal val inputEvents = MutableSharedFlow<GlassesInputEvent>(extraBufferCapacity = 64)

  // ---- fault injection ------------------------------------------------------------------------
  private data class Fault(val message: String, val remaining: Int)

  private val faults = MutableStateFlow<Map<Capability, Fault>>(emptyMap())

  /** Capability → message of currently armed faults (for the debug UI). */
  val activeFaults: StateFlow<Map<Capability, String>>
    get() = faultView

  private val faultView = MutableStateFlow<Map<Capability, String>>(emptyMap())

  /** Make the next [times] calls on [capability] fail with [message]. times = -1 → until cleared. */
  fun injectFault(capability: Capability, message: String = "Injected ${capability.label} failure", times: Int = 1) {
    require(times == -1 || times > 0) { "times must be > 0 or -1" }
    faults.update { it + (capability to Fault(message, times)) }
    publishFaults()
  }

  fun clearFault(capability: Capability) {
    faults.update { it - capability }
    publishFaults()
  }

  fun clearFaults() {
    faults.value = emptyMap()
    publishFaults()
  }

  /** Consumes one armed fault for [capability], if any. */
  internal fun takeFault(capability: Capability): HardwareError? {
    var taken: Fault? = null
    faults.update { current ->
      val fault = current[capability] ?: return@update current
      taken = fault
      when {
        fault.remaining == -1 -> current
        fault.remaining <= 1 -> current - capability
        else -> current + (capability to fault.copy(remaining = fault.remaining - 1))
      }
    }
    publishFaults()
    return taken?.let { HardwareError.Injected(capability, it.message) }
  }

  private fun publishFaults() {
    faultView.value = faults.value.mapValues { (_, f) -> if (f.remaining == -1) "${f.message} (persistent)" else f.message }
  }

  // ---- simulation controls --------------------------------------------------------------------

  /** Simulates Bluetooth loss / glasses folded: session ends, stream and inputs stop. */
  fun simulateDisconnect(reason: String = "Simulated link loss") {
    connection.value = ConnectionStatus(LinkPhase.DISCONNECTED, detail = reason)
    status.update { it?.copy(linked = false) }
    inputPhase.value = InputPhase.INACTIVE
  }

  fun setBattery(percent: Int) {
    status.update { it?.copy(batteryPercent = percent.coerceIn(0, 100)) }
  }

  fun setWorn(worn: Boolean) {
    status.update { it?.copy(worn = worn) }
  }

  /**
   * Emits an input event exactly like the SDK would: only while the input capability is ACTIVE.
   * Returns false when the event was dropped.
   */
  fun emitInput(event: GlassesInputEvent): Boolean {
    if (inputPhase.value != InputPhase.ACTIVE) return false
    return inputEvents.tryEmit(event)
  }

  /** Neural Band pinch → `Select` with source NEURAL_BAND. */
  fun simulateNeuralBandPinch(): Boolean = emitInput(GlassesInputEvent.Select(InputOrigin.NEURAL_BAND, clock()))

  fun simulateNeuralBandSwipe(direction: NavDir): Boolean =
      emitInput(GlassesInputEvent.Nav(direction, InputOrigin.NEURAL_BAND, clock()))

  fun simulateCaptureButton(press: CapturePress = CapturePress.SHORT): Boolean =
      emitInput(GlassesInputEvent.Capture(press, InputOrigin.CAPTURE_BUTTON, clock()))

  fun simulateActionButton(): Boolean = emitInput(GlassesInputEvent.ActionButton(InputOrigin.ACTION_BUTTON, clock()))

  fun simulateTouchpadDoubleTap(): Boolean = emitInput(GlassesInputEvent.Select(InputOrigin.TOUCHPAD, clock()))

  internal fun drainBattery(by: Int) {
    status.update { s -> s?.copy(batteryPercent = s.batteryPercent?.let { (it - by).coerceAtLeast(0) }) }
  }
}

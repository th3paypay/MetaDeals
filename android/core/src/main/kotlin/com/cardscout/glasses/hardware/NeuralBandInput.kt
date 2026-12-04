package com.cardscout.glasses.hardware

import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.StateFlow

/** Which surface produced an input (mirrors DAT InputSource 1.1.0). */
enum class InputOrigin { NEURAL_BAND, NEURAL_BAND_DRAG, TOUCHPAD, CAPTURE_BUTTON, ACTION_BUTTON, UNKNOWN }

enum class NavDir { UP, DOWN, LEFT, RIGHT }

enum class CapturePress { SHORT, HOLD, DOUBLE }

enum class DragPhase { DOWN, MOVE, UP }

sealed interface GlassesInputEvent {
  val origin: InputOrigin
  val timestampMs: Long

  data class Nav(val direction: NavDir, override val origin: InputOrigin, override val timestampMs: Long) : GlassesInputEvent

  data class Select(override val origin: InputOrigin, override val timestampMs: Long) : GlassesInputEvent

  data class Back(override val origin: InputOrigin, override val timestampMs: Long) : GlassesInputEvent

  data class ActionButton(override val origin: InputOrigin, override val timestampMs: Long) : GlassesInputEvent

  data class Capture(val press: CapturePress, override val origin: InputOrigin, override val timestampMs: Long) :
      GlassesInputEvent

  data class Drag(
      val phase: DragPhase,
      val x: Float,
      val y: Float,
      val dx: Float,
      val dy: Float,
      override val origin: InputOrigin,
      override val timestampMs: Long,
  ) : GlassesInputEvent
}

enum class InputPhase { INACTIVE, ACTIVATING, ACTIVE, FAILED }

/**
 * Neural Band (and temple touchpad / buttons) input. The DAT SDK delivers decoded interactions
 * (nav/select/drag), never raw EMG — see docs/META_DAT_RESEARCH.md.
 */
interface NeuralBandInput : HardwareComponent {
  override val capability: Capability get() = Capability.NEURAL_BAND

  val phase: StateFlow<InputPhase>

  val events: SharedFlow<GlassesInputEvent>

  suspend fun start(): HwResult<Unit>

  suspend fun stop()
}

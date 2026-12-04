package com.cardscout.glasses.hardware

import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.StateFlow

enum class StreamPhase { STOPPED, STARTING, STREAMING, PAUSED, FAILED }

/** Metadata for one video frame (pixel data is not surfaced; we only need liveness checks). */
data class StreamFrame(
    val width: Int,
    val height: Int,
    val presentationTimeUs: Long,
    val byteCount: Int,
    val compressed: Boolean,
)

interface CameraStream : HardwareComponent {
  override val capability: Capability get() = Capability.CAMERA_STREAM

  val phase: StateFlow<StreamPhase>

  /** Hot flow of frames while [phase] is STREAMING. */
  val frames: Flow<StreamFrame>

  suspend fun start(): HwResult<Unit>

  suspend fun stop()
}

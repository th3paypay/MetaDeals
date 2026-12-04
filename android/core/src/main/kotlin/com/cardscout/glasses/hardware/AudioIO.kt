package com.cardscout.glasses.hardware

data class AudioRoute(val name: String, val isGlasses: Boolean)

data class AudioLevel(
    /** RMS level in dBFS (0 = full scale, silence ≈ -90). */
    val rmsDbfs: Double,
    /** Peak absolute sample, 0..1. */
    val peak: Double,
    val route: AudioRoute,
    val sampleRateHz: Int,
    val durationMs: Long,
)

/**
 * Microphone routing. Per Meta's docs (microphones-and-speakers) the glasses mic reaches the phone
 * over Bluetooth HFP, not through a DAT API, so the real implementation uses Android AudioManager.
 */
interface AudioIO : HardwareComponent {
  override val capability: Capability get() = Capability.AUDIO

  /** Route phone audio input to the glasses mic (Bluetooth SCO/HFP). */
  suspend fun routeInputToGlasses(): HwResult<AudioRoute>

  suspend fun releaseRoute()

  /** Record for [durationMs] and report the level, for the mic acceptance test. */
  suspend fun measureInputLevel(durationMs: Long = 2_000): HwResult<AudioLevel>

  /**
   * The glasses' own microphone as 16 kHz mono PCM16 chunks (Meta toolkit audio stream), or an error when this
   * backend has none. Collect it while needed, then call [closeGlassesMic].
   */
  suspend fun openGlassesMic(): HwResult<kotlinx.coroutines.flow.Flow<ShortArray>> =
      HwResult.Err(HardwareError.Unsupported(capability, "No glasses microphone stream on this backend"))

  suspend fun closeGlassesMic() {}
}

package com.cardscout.glasses.hardware

import com.cardscout.glasses.api.ScanSource

/** A still photo, always delivered as JPEG bytes so it can be uploaded as-is. */
class CapturedPhoto(
    val jpeg: ByteArray,
    val width: Int?,
    val height: Int?,
    /** What to send as the backend `source` field. */
    val source: ScanSource,
    val capturedAtEpochMs: Long,
)

interface CameraCapture : HardwareComponent {
  override val capability: Capability get() = Capability.CAMERA_PHOTO

  suspend fun capturePhoto(): HwResult<CapturedPhoto>

  /**
   * A wide, full-resolution still for a whole shelf (real glasses: the standalone photo mode, 4032x3024, wider than the
   * stream's 9:16 crop). Defaults to [capturePhoto] where there is no such mode.
   *
   * [onTaken] runs the moment the shutter has fired, before the photo is on the phone (on real glasses the transfer
   * takes ~10 s more), so the wearer knows they can move on. [fine] asks for the least compression (real glasses: ~1.2 MB,
   * ~40 s over Bluetooth instead of ~300 KB, ~12 s) for small print like a card's collector number.
   */
  suspend fun captureStill(onTaken: () -> Unit = {}, fine: Boolean = false): HwResult<CapturedPhoto> =
      capturePhoto().also { onTaken() }

  /** Turn the camera off (real glasses keep it on after a photo until the result has been seen). */
  suspend fun release() {}
}

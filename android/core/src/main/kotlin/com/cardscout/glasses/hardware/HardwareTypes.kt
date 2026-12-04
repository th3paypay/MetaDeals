package com.cardscout.glasses.hardware

/** The individually testable glasses capabilities (one HardwareAcceptanceTest each). */
enum class Capability(val label: String) {
  CONNECTION("Connection"),
  PERMISSIONS("Permissions"),
  CAMERA_PHOTO("Camera photo"),
  CAMERA_STREAM("Camera stream"),
  AUDIO("Mic / audio"),
  DISPLAY("Glasses display"),
  NEURAL_BAND("Neural Band / glasses input"),
  DEVICE_STATUS("Device status"),
}

/**
 * How much we actually know about an implementation. NOTHING in this project has been run on
 * real glasses yet; the meta values only describe the evidence behind the code.
 */
enum class CapabilitySupport(val description: String) {
  SIMULATED("Simulated by the mock layer"),
  SDK_VERIFIED(
      "Uses Meta DAT SDK 1.1.0 APIs verified against the published artifact and samples — NOT yet tested on hardware"),
  PLATFORM_API(
      "Uses standard Android APIs as described in the Meta DAT docs — NOT yet tested on hardware"),
  NOT_YET_VERIFIED("SDK support unclear — not implemented (returns NotYetVerified)"),
  UNSUPPORTED("Not exposed by the SDK (returns Unsupported)"),
}

sealed interface HardwareError {
  val capability: Capability
  val message: String

  /** The SDK does not expose this capability to third-party apps. */
  data class Unsupported(override val capability: Capability, override val message: String) : HardwareError

  /** We could not verify the SDK API for this; intentionally not implemented. */
  data class NotYetVerified(override val capability: Capability, override val message: String) : HardwareError

  data class NotConnected(override val capability: Capability, override val message: String = "Glasses not connected") :
      HardwareError

  data class PermissionDenied(override val capability: Capability, override val message: String) : HardwareError

  data class Timeout(override val capability: Capability, override val message: String) : HardwareError

  data class DeviceFailure(
      override val capability: Capability,
      override val message: String,
      val cause: Throwable? = null,
  ) : HardwareError

  /** Produced only by the mock layer's fault injection. */
  data class Injected(override val capability: Capability, override val message: String) : HardwareError
}

class HardwareException(val error: HardwareError) : Exception("${error.capability.label}: ${error.message}")

sealed interface HwResult<out T> {
  data class Ok<T>(val value: T) : HwResult<T>

  data class Err(val error: HardwareError) : HwResult<Nothing>
}

val HwResult<*>.isOk: Boolean get() = this is HwResult.Ok

fun <T> HwResult<T>.getOrNull(): T? = (this as? HwResult.Ok)?.value

fun <T> HwResult<T>.errorOrNull(): HardwareError? = (this as? HwResult.Err)?.error

fun <T> HwResult<T>.getOrThrow(): T =
    when (this) {
      is HwResult.Ok -> value
      is HwResult.Err -> throw HardwareException(error)
    }

inline fun <T, R> HwResult<T>.map(transform: (T) -> R): HwResult<R> =
    when (this) {
      is HwResult.Ok -> HwResult.Ok(transform(value))
      is HwResult.Err -> this
    }

inline fun <T, R> HwResult<T>.flatMap(transform: (T) -> HwResult<R>): HwResult<R> =
    when (this) {
      is HwResult.Ok -> transform(value)
      is HwResult.Err -> this
    }

/** Common surface of every hardware component, so the UI can show a capability matrix. */
interface HardwareComponent {
  val capability: Capability
  val support: CapabilitySupport
}

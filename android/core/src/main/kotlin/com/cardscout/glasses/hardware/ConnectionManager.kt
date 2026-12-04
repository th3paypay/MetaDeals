package com.cardscout.glasses.hardware

import kotlinx.coroutines.flow.StateFlow

enum class LinkPhase {
  DISCONNECTED,
  /** Waiting for the user to approve this app in the Meta AI app (DAT registration). */
  REGISTERING,
  CONNECTING,
  CONNECTED,
  /** DAT session paused by the device (e.g. single tap on the temple). */
  PAUSED,
  FAILED,
}

data class ConnectionStatus(
    val phase: LinkPhase,
    val deviceName: String? = null,
    val detail: String? = null,
)

/** Discovery + registration + session lifecycle. */
interface ConnectionManager : HardwareComponent {
  override val capability: Capability get() = Capability.CONNECTION

  val status: StateFlow<ConnectionStatus>

  /** Registers (if needed) and opens a device session. Suspends until connected or failed. */
  suspend fun connect(): HwResult<Unit>

  suspend fun disconnect()
}

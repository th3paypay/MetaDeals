package com.cardscout.glasses.hardware

import kotlinx.coroutines.flow.StateFlow

data class DeviceStatusSnapshot(
    val name: String,
    val model: String,
    val linked: Boolean,
    val batteryPercent: Int? = null,
    val charging: Boolean? = null,
    val worn: Boolean? = null,
    val hingeOpen: Boolean? = null,
    val thermal: String? = null,
    val displayCapable: Boolean = false,
    val firmware: String? = null,
    val compatibility: String? = null,
)

interface DeviceStatus : HardwareComponent {
  override val capability: Capability get() = Capability.DEVICE_STATUS

  /** Most relevant known device, or null when none is paired/visible. */
  val snapshot: StateFlow<DeviceStatusSnapshot?>
}

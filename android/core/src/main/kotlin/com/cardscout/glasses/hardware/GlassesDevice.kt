package com.cardscout.glasses.hardware

import com.cardscout.glasses.hardware.mock.MockGlassesWorld

enum class HardwareBackend(val label: String) {
  MOCK("Simulated glasses"),
  META("Meta DAT SDK (real glasses)"),
}

/** Facade bundling one implementation of every capability. */
class GlassesDevice(
    val backend: HardwareBackend,
    val connection: ConnectionManager,
    val permissions: PermissionsManager,
    val camera: CameraCapture,
    val stream: CameraStream,
    val audio: AudioIO,
    val display: DisplayRenderer,
    val input: NeuralBandInput,
    val status: DeviceStatus,
    /** Non-null only for the mock backend: fault injection and input simulation controls. */
    val simulator: MockGlassesWorld? = null,
    private val onClose: () -> Unit = {},
) {
  val components: List<HardwareComponent>
    get() = listOf(connection, permissions, camera, stream, audio, display, input, status)

  fun supportMatrix(): Map<Capability, CapabilitySupport> = components.associate { it.capability to it.support }

  fun close() = onClose()
}

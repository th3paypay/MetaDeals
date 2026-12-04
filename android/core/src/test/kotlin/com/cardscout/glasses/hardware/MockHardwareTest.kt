package com.cardscout.glasses.hardware

import com.cardscout.glasses.api.ScanSource
import com.cardscout.glasses.hardware.mock.MockConfig
import com.cardscout.glasses.hardware.mock.MockDisplayRenderer
import com.cardscout.glasses.hardware.mock.MockGlassesFactory
import com.cardscout.glasses.hardware.mock.MockGlassesWorld
import com.cardscout.glasses.hardware.mock.SampleImages
import com.cardscout.glasses.model.HudDisplay
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.async
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.take
import kotlinx.coroutines.flow.toList
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Test

@OptIn(ExperimentalCoroutinesApi::class)
class MockHardwareTest {

  private fun TestScope.newDevice(config: MockConfig = MockConfig()): Pair<GlassesDevice, MockGlassesWorld> {
    val world = MockGlassesWorld(backgroundScope as CoroutineScope, config, clock = { testScheduler.currentTime })
    return MockGlassesFactory.create(world) to world
  }

  private suspend fun GlassesDevice.connectAndGrant() {
    assertTrue(connection.connect().isOk)
    assertEquals(PermissionState.GRANTED, permissions.request(GlassesPermission.CAMERA).getOrThrow())
    assertEquals(PermissionState.GRANTED, permissions.request(GlassesPermission.MICROPHONE).getOrThrow())
  }

  @Test
  fun `support matrix reports every capability as simulated`() = runTest {
    val (device, _) = newDevice()
    assertEquals(Capability.entries.toSet(), device.supportMatrix().keys)
    assertTrue(device.supportMatrix().values.all { it == CapabilitySupport.SIMULATED })
    assertEquals(HardwareBackend.MOCK, device.backend)
  }

  @Test
  fun `connect walks through registering and connecting`() = runTest {
    val (device, world) = newDevice()
    val phases = mutableListOf<LinkPhase>()
    val collector = launch { device.connection.status.collect { phases += it.phase } }
    runCurrent()
    val result = device.connection.connect()
    runCurrent()
    assertTrue(result.isOk)
    assertEquals(listOf(LinkPhase.DISCONNECTED, LinkPhase.REGISTERING, LinkPhase.CONNECTING, LinkPhase.CONNECTED), phases)
    assertTrue(world.registered)
    assertEquals(true, device.status.snapshot.value?.linked)
    collector.cancel()
  }

  @Test
  fun `capture before connect fails with NotConnected`() = runTest {
    val (device, _) = newDevice()
    val err = device.camera.capturePhoto().errorOrNull()
    assertTrue(err is HardwareError.NotConnected)
  }

  @Test
  fun `capture requires the glasses camera permission`() = runTest {
    val (device, _) = newDevice()
    device.connection.connect()
    assertEquals(PermissionState.UNKNOWN, device.permissions.check(GlassesPermission.CAMERA).getOrThrow())
    assertTrue(device.camera.capturePhoto().errorOrNull() is HardwareError.PermissionDenied)
  }

  @Test
  fun `permission request can be denied`() = runTest {
    val (device, world) = newDevice()
    device.connection.connect()
    world.permissionRequestOutcome = PermissionState.DENIED
    assertEquals(PermissionState.DENIED, device.permissions.request(GlassesPermission.CAMERA).getOrThrow())
    assertEquals(PermissionState.DENIED, device.permissions.check(GlassesPermission.CAMERA).getOrThrow())
  }

  @Test
  fun `permission request before registration fails`() = runTest {
    val (device, _) = newDevice()
    assertTrue(device.permissions.request(GlassesPermission.CAMERA).errorOrNull() is HardwareError.PermissionDenied)
  }

  @Test
  fun `capture returns the bundled sample JPEG and drains battery`() = runTest {
    val (device, _) = newDevice()
    device.connectAndGrant()
    val before = device.status.snapshot.value!!.batteryPercent!!
    val photo = device.camera.capturePhoto().getOrThrow()
    assertEquals(0xFF.toByte(), photo.jpeg[0])
    assertEquals(0xD8.toByte(), photo.jpeg[1])
    assertArrayEquals(SampleImages.sampleCardJpeg(), photo.jpeg)
    assertEquals(SampleImages.SAMPLE_WIDTH, photo.width)
    assertEquals(ScanSource.SIMULATOR, photo.source)
    assertEquals(before - 1, device.status.snapshot.value!!.batteryPercent)
  }

  @Test
  fun `custom photo can be injected`() = runTest {
    val (device, world) = newDevice()
    device.connectAndGrant()
    world.setPhoto(byteArrayOf(1, 2, 3))
    assertArrayEquals(byteArrayOf(1, 2, 3), device.camera.capturePhoto().getOrThrow().jpeg)
  }

  @Test
  fun `injected fault fails exactly once`() = runTest {
    val (device, world) = newDevice()
    device.connectAndGrant()
    world.injectFault(Capability.CAMERA_PHOTO, "lens cap on")
    assertEquals(mapOf(Capability.CAMERA_PHOTO to "lens cap on"), world.activeFaults.value)
    val err = device.camera.capturePhoto().errorOrNull()
    assertEquals(HardwareError.Injected(Capability.CAMERA_PHOTO, "lens cap on"), err)
    assertTrue(world.activeFaults.value.isEmpty())
    assertTrue(device.camera.capturePhoto().isOk)
  }

  @Test
  fun `persistent fault holds until cleared`() = runTest {
    val (device, world) = newDevice()
    world.injectFault(Capability.CONNECTION, "BT off", times = -1)
    assertTrue(device.connection.connect().errorOrNull() is HardwareError.Injected)
    assertEquals(LinkPhase.FAILED, device.connection.status.value.phase)
    assertTrue(device.connection.connect().errorOrNull() is HardwareError.Injected)
    world.clearFaults()
    assertTrue(device.connection.connect().isOk)
  }

  @Test
  fun `stream emits frames and stops on disconnect`() = runTest {
    val (device, world) = newDevice(MockConfig(frameIntervalMs = 100))
    device.connectAndGrant()
    val frames = async { device.stream.frames.take(3).toList() }
    runCurrent()
    assertTrue(device.stream.start().isOk)
    advanceTimeBy(350)
    assertEquals(3, frames.await().size)
    assertEquals(StreamPhase.STREAMING, device.stream.phase.value)
    world.simulateDisconnect()
    advanceTimeBy(200)
    assertEquals(StreamPhase.STOPPED, device.stream.phase.value)
    assertEquals(LinkPhase.DISCONNECTED, device.connection.status.value.phase)
  }

  @Test
  fun `input events are dropped until the capability is active`() = runTest {
    val (device, world) = newDevice()
    device.connectAndGrant()
    assertFalse(world.simulateNeuralBandPinch())
    val first = async { device.input.events.first() }
    runCurrent()
    assertTrue(device.input.start().isOk)
    assertEquals(InputPhase.ACTIVE, device.input.phase.value)
    assertTrue(world.simulateNeuralBandPinch())
    val event = first.await()
    assertTrue(event is GlassesInputEvent.Select)
    assertEquals(InputOrigin.NEURAL_BAND, event.origin)
  }

  @Test
  fun `display stores normalized payloads`() = runTest {
    val (device, _) = newDevice()
    device.connection.connect()
    val long = HudDisplay(headline = "A very very long headline that will not fit", lines = (1..9).map { "line $it" }, accent = "AMBER")
    assertTrue(device.display.render(long).isOk)
    val shown = device.display.lastRendered.value!!
    assertEquals(6, shown.lines.size)
    assertTrue(shown.headline.endsWith("…"))
    assertEquals("amber", shown.accent)
    assertEquals(1, (device.display as MockDisplayRenderer).history.size)
    assertTrue(device.display.clear().isOk)
    assertEquals(null, device.display.lastRendered.value)
  }

  @Test
  fun `audio level is reported from the simulated glasses mic`() = runTest {
    val (device, _) = newDevice()
    device.connectAndGrant()
    val route = device.audio.routeInputToGlasses().getOrThrow()
    assertTrue(route.isGlasses)
    val level = device.audio.measureInputLevel(500).getOrThrow()
    // 0.25 amplitude sine → RMS 0.1768 → -15.05 dBFS
    assertEquals(-15.05, level.rmsDbfs, 0.05)
    assertEquals(0.25, level.peak, 0.001)
    assertEquals(16_000, level.sampleRateHz)
  }

  @Test
  fun `device status reflects battery and wear changes`() = runTest {
    val (device, world) = newDevice()
    world.setBattery(12)
    world.setWorn(false)
    val snap = device.status.snapshot.value
    assertNotNull(snap)
    assertEquals(12, snap!!.batteryPercent)
    assertEquals(false, snap.worn)
    assertTrue(snap.displayCapable)
    advanceUntilIdle()
  }
}

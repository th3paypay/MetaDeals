package com.cardscout.glasses

import android.Manifest
import android.util.Log
import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.rules.ActivityScenarioRule
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import androidx.test.rule.GrantPermissionRule
import com.cardscout.glasses.api.ApiResult
import com.cardscout.glasses.api.ScanSource
import com.cardscout.glasses.api.ScanUpload
import com.cardscout.glasses.api.errorMessage
import com.cardscout.glasses.hardware.Capability
import com.cardscout.glasses.hardware.GlassesDevice
import com.cardscout.glasses.hardware.GlassesInputEvent
import com.cardscout.glasses.hardware.GlassesPermission
import com.cardscout.glasses.hardware.HardwareBackend
import com.cardscout.glasses.hardware.HwResult
import com.cardscout.glasses.hardware.InputOrigin
import com.cardscout.glasses.hardware.LinkPhase
import com.cardscout.glasses.hardware.PermissionState
import com.cardscout.glasses.hud.HudFormatter
import java.io.File
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import kotlinx.coroutines.withTimeoutOrNull
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Assume.assumeTrue
import org.junit.Before
import org.junit.FixMethodOrder
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.junit.runners.MethodSorters

/**
 * One test per glasses capability, meant to be run on a phone paired with Meta Ray-Ban Display
 * glasses + Neural Band, using the **meta** flavor:
 *
 *   ./gradlew :app:connectedMetaDebugAndroidTest \
 *     -Pandroid.testInstrumentationRunnerArguments.hardware=meta \
 *     -Pandroid.testInstrumentationRunnerArguments.class=com.cardscout.glasses.HardwareAcceptanceTest
 *
 * Optional args: baseUrl, deviceToken (backend round trip; otherwise the app's saved settings).
 * Several tests need a human: approve registration/permissions in Meta AI, speak, pinch. Watch
 * `adb logcat -s HardwareAcceptance`.
 *
 * Against the simulated backend (mock flavor, or hardware=mock) every test is SKIPPED with a
 * reason: the simulator is covered by :core unit tests, and a mock pass here would prove nothing.
 */
@RunWith(AndroidJUnit4::class)
@FixMethodOrder(MethodSorters.NAME_ASCENDING) // t1 connect → t8 backend, so prompts come in a sensible order
class HardwareAcceptanceTest {
  @get:Rule
  val permissions: GrantPermissionRule =
      GrantPermissionRule.grant(Manifest.permission.RECORD_AUDIO, Manifest.permission.BLUETOOTH_CONNECT)

  // The activity attaches the DAT ActivityResult bridge (registration + permission flows).
  @get:Rule val activity = ActivityScenarioRule(MainActivity::class.java)

  private val args = InstrumentationRegistry.getArguments()
  private lateinit var graph: AppGraph
  private lateinit var device: GlassesDevice

  @Before
  fun setUp(): Unit = runBlocking {
    val app = ApplicationProvider.getApplicationContext<CardScoutApplication>()
    graph = app.graph
    args.getString("hardware")?.let { wanted ->
      val useMeta = wanted.equals("meta", ignoreCase = true)
      graph.settings.setUseRealGlasses(useMeta)
      val expected = if (useMeta && graph.hooks.metaAvailable) HardwareBackend.META else HardwareBackend.MOCK
      withTimeoutOrNull(5_000) { graph.glasses.first { it.backend == expected } }
    }
    device = graph.glasses.value
    note("backend=${device.backend} flavor=${graph.hooks.flavorName}")
  }

  private fun requireRealHardware(capability: Capability) {
    assumeTrue(
        "SKIPPED ${capability.label}: running against ${device.backend.label} (flavor '${graph.hooks.flavorName}'). " +
            "This test only means something on real glasses: install the meta flavor and pass " +
            "-Pandroid.testInstrumentationRunnerArguments.hardware=meta",
        device.backend == HardwareBackend.META,
    )
  }

  private fun note(msg: String) {
    Log.i(TAG, msg)
  }

  private suspend fun ensureConnected() {
    if (device.connection.status.value.phase == LinkPhase.CONNECTED) return
    note("Connecting… approve CardScout in the Meta AI app if prompted")
    val r = withTimeout(240_000) { device.connection.connect() }
    if (r is HwResult.Err) fail("connect failed: ${r.error}")
  }

  private suspend fun ensurePermission(p: GlassesPermission) {
    val current = (device.permissions.check(p) as? HwResult.Ok)?.value
    if (current == PermissionState.GRANTED) return
    note("Requesting $p — tap Allow in the Meta AI app")
    val r = withTimeout(120_000) { device.permissions.request(p) }
    assertEquals("$p permission", PermissionState.GRANTED, (r as? HwResult.Ok)?.value)
  }

  @Test
  fun t1_connectionAndDeviceStatus(): Unit = runBlocking {
    requireRealHardware(Capability.CONNECTION)
    ensureConnected()
    assertEquals(LinkPhase.CONNECTED, device.connection.status.value.phase)
    val status = withTimeoutOrNull(10_000) { device.status.snapshot.first { it?.linked == true } }
    note("device status: $status")
    assertTrue("device status should report a linked device", status != null)
    assertTrue("expected display-capable glasses (Ray-Ban Display)", status!!.displayCapable)
  }

  @Test
  fun t2_permissions(): Unit = runBlocking {
    requireRealHardware(Capability.PERMISSIONS)
    ensureConnected()
    ensurePermission(GlassesPermission.CAMERA)
    ensurePermission(GlassesPermission.MICROPHONE)
  }

  @Test
  fun t3_photoCapture(): Unit = runBlocking {
    requireRealHardware(Capability.CAMERA_PHOTO)
    ensureConnected()
    ensurePermission(GlassesPermission.CAMERA)
    val r = withTimeout(60_000) { device.camera.capturePhoto() }
    val photo = r.orFail("capture")
    assertEquals(0xFF.toByte(), photo.jpeg[0])
    assertEquals(0xD8.toByte(), photo.jpeg[1])
    assertTrue((photo.width ?: 0) > 0)
    assertEquals(ScanSource.GLASSES, photo.source)
    val out = File(graph.app.getExternalFilesDir(null), "acceptance_photo.jpg").apply { writeBytes(photo.jpeg) }
    note("photo ${photo.width}x${photo.height} saved to ${out.absolutePath} — review it manually (adb pull)")
  }

  @Test
  fun t4_streamFrames(): Unit = runBlocking {
    requireRealHardware(Capability.CAMERA_STREAM)
    ensureConnected()
    ensurePermission(GlassesPermission.CAMERA)
    var frames = 0
    var lastSize = ""
    val job = launch { device.stream.frames.collect { frames++; lastSize = "${it.width}x${it.height}" } }
    try {
      val r = withTimeout(60_000) { device.stream.start() }
      assertTrue("stream start: $r", r is HwResult.Ok)
      kotlinx.coroutines.delay(10_000)
    } finally {
      job.cancel()
      device.stream.stop()
    }
    note("stream: $frames frames in 10 s, $lastSize")
    assertTrue("expected ≥10 frames in 10 s (configured 15 fps), got $frames", frames >= 10)
  }

  @Test
  fun t5_micAudioLevel(): Unit = runBlocking {
    requireRealHardware(Capability.AUDIO)
    ensureConnected()
    note(">>> SPEAK continuously for 4 seconds now <<<")
    val r = withTimeout(30_000) { device.audio.measureInputLevel(4_000) }
    device.audio.releaseRoute()
    val level = r.orFail("mic")
    note("mic: %.1f dBFS peak %.2f via %s".format(level.rmsDbfs, level.peak, level.route.name))
    assertTrue("audio should be routed from the glasses (got ${level.route.name})", level.route.isGlasses)
    assertTrue("level too low (${level.rmsDbfs} dBFS) — was anyone speaking?", level.rmsDbfs > -50.0)
  }

  @Test
  fun t6_displayRender(): Unit = runBlocking {
    requireRealHardware(Capability.DISPLAY)
    ensureConnected()
    val hud = HudFormatter.message("Acceptance test", "Display render OK?", "Check the glasses.", accent = "green", footer = "t6")
    val r = withTimeout(60_000) { device.display.render(hud) }
    assertTrue("display render: $r", r is HwResult.Ok)
    note("Display accepted content. CONFIRM VISUALLY that 'Acceptance test' is shown on the glasses.")
    kotlinx.coroutines.delay(5_000)
  }

  @Test
  fun t7_neuralBandEvent(): Unit = runBlocking {
    requireRealHardware(Capability.NEURAL_BAND)
    ensureConnected()
    val start = withTimeout(30_000) { device.input.start() }
    assertTrue("inputs start: $start (is Inputs enabled for the app in Wearables Developer Center?)", start is HwResult.Ok)
    note(">>> PINCH with the Neural Band (or swipe) within 30 seconds <<<")
    val event: GlassesInputEvent? =
        withTimeoutOrNull(30_000) { device.input.events.first { it.origin == InputOrigin.NEURAL_BAND } }
    note("neural band event: $event")
    assertTrue("no Neural Band event received in 30 s", event != null)
  }

  @Test
  fun t8_backendRoundTrip(): Unit = runBlocking {
    requireRealHardware(Capability.CAMERA_PHOTO)
    args.getString("baseUrl")?.let { url -> graph.settings.setBackend(url, args.getString("deviceToken") ?: graph.settings.current().deviceToken) }
    val settings = graph.settings.current()
    assumeTrue("SKIPPED backend round trip: no baseUrl/deviceToken configured", settings.baseUrl.isNotBlank() && settings.deviceToken.isNotBlank())
    val health = graph.api.health()
    assertTrue("backend health at ${settings.baseUrl}: ${health.errorMessage()}", health is ApiResult.Success)

    ensureConnected()
    ensurePermission(GlassesPermission.CAMERA)
    val photo = withTimeout(60_000) { device.camera.capturePhoto() }.orFail("glasses capture")
    val upload = graph.api.submitScan(ScanUpload(image = photo.jpeg, source = ScanSource.GLASSES, voiceCommand = "acceptance test"))
    val scan = (upload as? ApiResult.Success)?.value ?: throw AssertionError("upload failed: ${upload.errorMessage()}")
    note("scan ${scan.id}: ${scan.status} ${scan.card?.name} verdict=${scan.recommendation?.verdict}")
    assertTrue(scan.id.isNotBlank())
    val fetched = graph.api.getScan(scan.id)
    assertEquals(scan.id, (fetched as? ApiResult.Success)?.value?.id)
    scan.hudPages.firstOrNull()?.let { device.display.render(it) }
  }

  private fun <T> HwResult<T>.orFail(what: String): T =
      when (this) {
        is HwResult.Ok -> value
        is HwResult.Err -> throw AssertionError("$what failed: ${error.capability.label}: ${error.message}")
      }

  private companion object {
    const val TAG = "HardwareAcceptance"
  }
}

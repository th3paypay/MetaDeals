package com.cardscout.glasses.input

import com.cardscout.glasses.hardware.CapturePress
import com.cardscout.glasses.hardware.DragPhase
import com.cardscout.glasses.hardware.GlassesInputEvent
import com.cardscout.glasses.hardware.InputOrigin
import com.cardscout.glasses.hardware.NavDir
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Test

@OptIn(ExperimentalCoroutinesApi::class)
class InputActionMapperTest {
  private val mapper = InputActionMapper(shortPressWindowMs = 450, doubleSelectWindowMs = 400)

  private fun TestScope.wire(): Pair<MutableSharedFlow<GlassesInputEvent>, MutableList<AppAction>> {
    val events = MutableSharedFlow<GlassesInputEvent>()
    val out = mutableListOf<AppAction>()
    (backgroundScope as CoroutineScope).launch { mapper.actions(events).collect { out += it } }
    runCurrent()
    return events to out
  }

  private fun pinch(t: Long) = GlassesInputEvent.Select(InputOrigin.NEURAL_BAND, t)

  @Test
  fun `single pinch scans after the double-pinch window`() = runTest {
    val (events, out) = wire()
    events.emit(pinch(1))
    advanceTimeBy(350)
    assertEquals(emptyList<AppAction>(), out)
    advanceTimeBy(100)
    assertEquals(listOf(AppAction.SCAN), out)
  }

  @Test
  fun `double pinch dismisses and does not scan`() = runTest {
    val (events, out) = wire()
    events.emit(pinch(1))
    advanceTimeBy(200)
    events.emit(pinch(2))
    advanceTimeBy(1_000)
    assertEquals(listOf(AppAction.DISMISS), out)
  }

  @Test
  fun `two slow pinches are two scans`() = runTest {
    val (events, out) = wire()
    events.emit(pinch(1))
    advanceTimeBy(600)
    events.emit(pinch(2))
    advanceTimeBy(600)
    assertEquals(listOf(AppAction.SCAN, AppAction.SCAN), out)
  }

  @Test
  fun `swipes move focus on either axis`() = runTest {
    val (events, out) = wire()
    events.emit(GlassesInputEvent.Nav(NavDir.RIGHT, InputOrigin.NEURAL_BAND, 1))
    events.emit(GlassesInputEvent.Nav(NavDir.RIGHT, InputOrigin.NEURAL_BAND, 2))
    events.emit(GlassesInputEvent.Nav(NavDir.LEFT, InputOrigin.NEURAL_BAND, 3))
    events.emit(GlassesInputEvent.Nav(NavDir.UP, InputOrigin.NEURAL_BAND, 4))
    events.emit(GlassesInputEvent.ActionButton(InputOrigin.ACTION_BUTTON, 5))
    runCurrent()
    // UP = previous: the temple touchpad may report forward/back swipes vertically
    assertEquals(listOf(AppAction.NEXT_PAGE, AppAction.NEXT_PAGE, AppAction.PREVIOUS_PAGE, AppAction.PREVIOUS_PAGE, AppAction.VOICE), out)
  }

  @Test
  fun `a finished band thumb slide becomes one focus step`() = runTest {
    val (events, out) = wire()
    events.emit(GlassesInputEvent.Drag(DragPhase.DOWN, 0.5f, 0.5f, 0f, 0f, InputOrigin.NEURAL_BAND_DRAG, 1))
    events.emit(GlassesInputEvent.Drag(DragPhase.MOVE, 0.6f, 0.5f, 0.1f, 0f, InputOrigin.NEURAL_BAND_DRAG, 2))
    events.emit(GlassesInputEvent.Drag(DragPhase.UP, 0.7f, 0.52f, 0.1f, 0.02f, InputOrigin.NEURAL_BAND_DRAG, 3))
    events.emit(GlassesInputEvent.Drag(DragPhase.DOWN, 0.5f, 0.5f, 0f, 0f, InputOrigin.NEURAL_BAND_DRAG, 4))
    events.emit(GlassesInputEvent.Drag(DragPhase.UP, 0.49f, 0.5f, -0.01f, 0f, InputOrigin.NEURAL_BAND_DRAG, 5))  // jitter
    runCurrent()
    assertEquals(listOf(AppAction.NEXT_PAGE), out)
  }

  @Test
  fun `capture short press scans only after the double-press window`() = runTest {
    val (events, out) = wire()
    events.emit(GlassesInputEvent.Capture(CapturePress.SHORT, InputOrigin.CAPTURE_BUTTON, 1))
    advanceTimeBy(400)
    assertEquals(emptyList<AppAction>(), out)
    advanceTimeBy(100)
    assertEquals(listOf(AppAction.SCAN), out)
  }

  @Test
  fun `capture short then double press yields a single VOICE (known DAT issue)`() = runTest {
    val (events, out) = wire()
    events.emit(GlassesInputEvent.Capture(CapturePress.SHORT, InputOrigin.CAPTURE_BUTTON, 1))
    advanceTimeBy(150)
    events.emit(GlassesInputEvent.Capture(CapturePress.DOUBLE, InputOrigin.CAPTURE_BUTTON, 2))
    advanceTimeBy(1000)
    assertEquals(listOf(AppAction.VOICE), out)
  }

  @Test
  fun `drag is ignored and back dismisses`() {
    assertEquals(null, mapper.mapImmediate(GlassesInputEvent.Drag(DragPhase.MOVE, 0f, 0f, 1f, 1f, InputOrigin.NEURAL_BAND_DRAG, 1)))
    assertEquals(AppAction.DISMISS, mapper.mapImmediate(GlassesInputEvent.Back(InputOrigin.TOUCHPAD, 1)))
  }
}

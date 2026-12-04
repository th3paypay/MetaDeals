package com.cardscout.glasses.input

import com.cardscout.glasses.hardware.CapturePress
import com.cardscout.glasses.hardware.DragPhase
import com.cardscout.glasses.hardware.GlassesInputEvent
import com.cardscout.glasses.hardware.NavDir
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.channelFlow
import kotlinx.coroutines.launch

/** What the app should do in response to glasses / Neural Band input. */
enum class AppAction { SCAN, VOICE, DISMISS, NEXT_PAGE, PREVIOUS_PAGE }

/**
 * Maps glasses input to app actions:
 *
 * - Neural Band pinch (`Select`) → SCAN (capture)
 * - Two `Select`s within [doubleSelectWindowMs] ("double pinch") → DISMISS
 * - Swipe RIGHT / LEFT (`Nav`) → NEXT_PAGE / PREVIOUS_PAGE through `display_pages`
 * - Capture button: short → SCAN, double / hold → VOICE
 * - Action button → VOICE
 * - Back → DISMISS (real glasses don't deliver Back yet per the DAT docs)
 *
 * UNVERIFIED: DAT 1.1.0 has no distinct "double pinch" event; we synthesize it from two `Select`
 * events. Whether the band actually emits two Selects for a double pinch (or the system eats it)
 * must be checked on hardware. A single Select therefore waits [doubleSelectWindowMs] before it
 * becomes SCAN.
 *
 * Known DAT issue (docs knownissues): a capture double press arrives as SHORT_PRESS followed by
 * DOUBLE_PRESS, so SHORT_PRESS is held for [shortPressWindowMs] and dropped if DOUBLE follows.
 */
class InputActionMapper(
    private val shortPressWindowMs: Long = 450,
    private val doubleSelectWindowMs: Long = 400,
) {

  fun actions(events: Flow<GlassesInputEvent>): Flow<AppAction> = channelFlow {
    var pendingShortPress: Job? = null
    var pendingSelect: Job? = null
    // Neural Band thumb slide arrives as Drag DOWN/MOVE.../UP; one finished slide = one step of focus.
    var dragX = 0f
    var dragY = 0f
    events.collect { event ->
      when {
        event is GlassesInputEvent.Drag -> {
          when (event.phase) {
            DragPhase.DOWN -> { dragX = 0f; dragY = 0f }
            DragPhase.MOVE -> { dragX += event.dx; dragY += event.dy }
            DragPhase.UP -> {
              dragX += event.dx
              dragY += event.dy
              swipeAction(dragX, dragY)?.let { send(it) }
            }
          }
        }
        event is GlassesInputEvent.Select -> {
          if (pendingSelect?.isActive == true) {
            pendingSelect?.cancel()
            pendingSelect = null
            send(AppAction.DISMISS)
          } else {
            pendingSelect = launch {
              delay(doubleSelectWindowMs)
              send(AppAction.SCAN)
            }
          }
        }
        event is GlassesInputEvent.Capture && event.press == CapturePress.SHORT -> {
          pendingShortPress?.cancel()
          pendingShortPress = launch {
            delay(shortPressWindowMs)
            send(AppAction.SCAN)
          }
        }
        event is GlassesInputEvent.Capture && event.press == CapturePress.DOUBLE -> {
          pendingShortPress?.cancel()
          pendingShortPress = null
          send(AppAction.VOICE)
        }
        else -> mapImmediate(event)?.let { send(it) }
      }
    }
  }

  /**
   * A finished band slide -> next/previous, by its dominant axis (right or down = next). Slides shorter than
   * [minSwipe] (in the SDK's drag units) are ignored as jitter. UNCALIBRATED: units come from the SDK; tune on hardware.
   */
  fun swipeAction(dx: Float, dy: Float, minSwipe: Float = 0.05f): AppAction? {
    val (main, size) = if (kotlin.math.abs(dx) >= kotlin.math.abs(dy)) dx to kotlin.math.abs(dx) else dy to kotlin.math.abs(dy)
    if (size < minSwipe) return null
    return if (main > 0) AppAction.NEXT_PAGE else AppAction.PREVIOUS_PAGE
  }

  /** Single-event mapping, without the double-press / double-pinch buffering. */
  fun mapImmediate(event: GlassesInputEvent): AppAction? =
      when (event) {
        is GlassesInputEvent.Select -> AppAction.SCAN
        is GlassesInputEvent.ActionButton -> AppAction.VOICE
        is GlassesInputEvent.Back -> AppAction.DISMISS
        is GlassesInputEvent.Nav ->
            when (event.direction) {
              NavDir.RIGHT -> AppAction.NEXT_PAGE
              NavDir.LEFT -> AppAction.PREVIOUS_PAGE
              // the temple touchpad may report its forward/back swipe on either axis
              NavDir.DOWN -> AppAction.NEXT_PAGE
              NavDir.UP -> AppAction.PREVIOUS_PAGE
            }
        is GlassesInputEvent.Capture -> if (event.press == CapturePress.SHORT) AppAction.SCAN else AppAction.VOICE
        is GlassesInputEvent.Drag -> null
      }
}

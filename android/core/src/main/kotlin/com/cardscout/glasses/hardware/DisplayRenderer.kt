package com.cardscout.glasses.hardware

import com.cardscout.glasses.model.HudDisplay
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.StateFlow

/**
 * A button drawn on the glasses display. On Ray-Ban Display a Neural Band pinch "clicks" the focused button and a
 * swipe moves focus; the click comes back to the phone app as [id] on [DisplayRenderer.clicks]. Verified on hardware:
 * without anything clickable on the card, a pinch makes the glasses leave the app (SESSION_ENDED_BY_DEVICE).
 */
data class HudButton(val id: String, val label: String, val primary: Boolean = false)

/**
 * Pushes a HUD payload to the glasses' 600x600 monocular display. The phone app ALWAYS renders
 * its own preview of [HudDisplay]; this interface is only about the glasses.
 */
interface DisplayRenderer : HardwareComponent {
  override val capability: Capability get() = Capability.DISPLAY

  /** Last payload successfully delivered to the (real or simulated) glasses. */
  val lastRendered: StateFlow<HudDisplay?>

  /** Ids of [HudButton]s the wearer clicked (pinch on the focused button, or on the card for the primary one). */
  val clicks: SharedFlow<String>

  suspend fun render(display: HudDisplay, buttons: List<HudButton> = emptyList()): HwResult<Unit>

  suspend fun clear(): HwResult<Unit>
}

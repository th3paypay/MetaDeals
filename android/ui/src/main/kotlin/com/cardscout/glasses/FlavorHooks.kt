package com.cardscout.glasses

import android.app.Application
import android.content.Context
import android.content.Intent
import androidx.activity.ComponentActivity
import com.cardscout.glasses.hardware.GlassesDevice
import kotlinx.coroutines.CoroutineScope

/** A flavor-specific button on the Connect screen (e.g. "Update DAT glasses app"). */
class FlavorAction(val label: String, val run: () -> String?)

/**
 * Everything that differs between the `mock` and `meta` app flavors. Implemented in
 * app/src/mock and app/src/meta so that only the meta flavor links the Meta DAT SDK.
 */
interface FlavorHooks {
  val flavorName: String

  /** True only in the meta flavor (the DAT SDK is on the classpath). */
  val metaAvailable: Boolean

  val defaultBaseUrl: String

  /** Default for the "use real glasses" toggle on first launch. */
  val defaultUseRealGlasses: Boolean

  /** Android runtime permissions to request at startup. */
  val androidPermissions: List<String>

  fun onActivityCreated(activity: ComponentActivity) {}

  fun onActivityDestroyed(activity: ComponentActivity) {}

  fun onNewIntent(activity: ComponentActivity, intent: Intent?) {}

  /** True when [intent] is a "Hey Meta, start CardScout" launch (meta flavor). */
  fun isVoiceLaunch(intent: Intent?): Boolean = false

  /** Called once the [androidPermissions] are granted (meta: Wearables.initialize). */
  fun onAndroidPermissionsGranted(context: Context) {}

  /** Real-glasses device, or null when the flavor doesn't include the SDK. */
  fun createMetaDevice(context: Context, scope: CoroutineScope): GlassesDevice? = null

  fun extraConnectActions(device: GlassesDevice): List<FlavorAction> = emptyList()
}

/** Base Application; the app module's flavor supplies [hooks]. */
abstract class CardScoutApplication : Application() {
  abstract val hooks: FlavorHooks

  val graph: AppGraph by lazy { AppGraph(this, hooks) }
}

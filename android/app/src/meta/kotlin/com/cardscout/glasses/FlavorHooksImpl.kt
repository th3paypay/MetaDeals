package com.cardscout.glasses

import android.Manifest
import android.content.Context
import android.content.Intent
import android.util.Log
import androidx.activity.ComponentActivity
import com.cardscout.glasses.hardware.GlassesDevice
import com.cardscout.glasses.hardware.HwResult
import com.cardscout.glasses.hardware.meta.MetaActivityBridge
import com.cardscout.glasses.hardware.meta.MetaConnectionManager
import com.cardscout.glasses.hardware.meta.MetaGlassesFactory
import com.cardscout.glasses.hardware.meta.MetaSdk
import com.cardscout.glasses.hardware.meta.MetaVoice
import com.cardscout.glasses.hardware.meta.GlanceCard
import com.cardscout.glasses.hud.HudFormatter
import com.cardscout.glasses.model.GlassesMode
import com.cardscout.glasses.model.HudDisplay
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch

/** meta flavor: real Meta DAT SDK implementations (UNTESTED on hardware) + simulator toggle. */
class FlavorHooksImpl(override val defaultBaseUrl: String) : FlavorHooks {
  override val flavorName = "meta"
  override val metaAvailable = true
  override val defaultUseRealGlasses = true
  // BLUETOOTH_CONNECT before Wearables.initialize (samples/DisplayAccess MainActivity).
  // POST_NOTIFICATIONS: the "connected to your glasses" notification of the foreground service that keeps the link alive
  override val androidPermissions =
      listOf(Manifest.permission.BLUETOOTH_CONNECT, Manifest.permission.RECORD_AUDIO, Manifest.permission.POST_NOTIFICATIONS)

  private val bridge = MetaActivityBridge()
  private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)

  override fun onActivityCreated(activity: ComponentActivity) = bridge.attach(activity)

  override fun onActivityDestroyed(activity: ComponentActivity) = bridge.detach(activity)

  override fun onNewIntent(activity: ComponentActivity, intent: Intent?) {
    // debug: `am start -n com.cardscout.glasses/.MainActivity --ez glance_preview true` draws sample glasses cards
    if (intent?.getBooleanExtra("glance_preview", false) == true) {
      // samples: glance_samples.json (a JSON list of HUD pages, e.g. real Spark output pushed over adb) or the built-ins
      activity.getExternalFilesDir(null)?.let { dir ->
        val json = java.io.File(dir, "glance_samples.json")
        val samples = if (json.isFile) runCatching {
          com.cardscout.glasses.model.CardScoutJson.decodeFromString(
              kotlinx.serialization.builtins.ListSerializer(HudDisplay.serializer()), json.readText())
        }.getOrNull() else null
        dir.listFiles { f -> f.name.startsWith("glance_") && f.name.endsWith(".png") }?.forEach { it.delete() }
        GlanceCard.writeSamples(dir, (samples ?: GlanceSamples.all).map { HudFormatter.normalize(it) })
      }
      return
    }
    bridge.handleIntent(activity, intent)
  }

  override fun isVoiceLaunch(intent: Intent?): Boolean = MetaVoice.isLaunchIntent(intent)

  override fun onAndroidPermissionsGranted(context: Context) {
    val r = MetaSdk.ensureInitialized(context)
    if (r is HwResult.Err) {
      Log.e("CardScout", "DAT init failed: ${r.error.message}")
      return
    }
    val app = context.applicationContext as CardScoutApplication
    MetaVoice.start(scope) { app.graph.voiceLaunches.tryEmit(Unit) }
  }

  override fun createMetaDevice(context: Context, scope: CoroutineScope): GlassesDevice =
      MetaGlassesFactory.create(context, scope, bridge)

  override fun extraConnectActions(device: GlassesDevice): List<FlavorAction> {
    val meta = device.connection as? MetaConnectionManager ?: return emptyList()
    return listOf(
        FlavorAction("Update DAT glasses app") { meta.openDatGlassesAppUpdate() },
        FlavorAction("Open glasses firmware update") { meta.openFirmwareUpdate() },
        FlavorAction("Unregister from Meta AI") {
          scope.launch { meta.unregister() }
          null
        },
    )
  }
}

/** Typical cards for the glance preview: home, launch, answers, a card scan, a thrift price, captions, an error. */
private object GlanceSamples {
  val all: List<HudDisplay> = GlassesMode.entries.map { HudFormatter.home(it) } + listOf(
      HudFormatter.LAUNCH,
      // real Spark answers ("what is this?", Dec 2026)
      HudDisplay(layout = "message", kicker = "LOOK · SPARK", icon = "eye", accent = "violet", headline = "KitchenAid Artisan",
          lines = listOf("Red stand mixer", "Model 5KSM150PS"), footer = "1/3 · say “price it” for eBay value"),
      HudDisplay(layout = "message", kicker = "LOOK · SPARK", icon = "eye", accent = "violet", headline = "Pyrex Harvest Moon bowl",
          lines = listOf("1950s-1960s design", "Teal pattern on white glass"), footer = "1/3"),
      HudDisplay(layout = "message", kicker = "LOOK · SPARK", icon = "eye", accent = "violet", headline = "Fun fact",
          subhead = "Nutella 400 g", lines = listOf("Nutella was first created in Italy in 1964 by Ferrero."), footer = "3/3"),
      HudDisplay(layout = "message", headline = "Charizard ex 199/165", verdict = "BUY · $42", accent = "green", icon = "card",
          lines = listOf("Market $58 · ask $42", "Centering 55/45 · PSA 9 cap")),
      HudDisplay(layout = "message", kicker = "DEALS", icon = "tag", accent = "amber", headline = "Pyrex Butterprint bowl",
          verdict = "FLIP · ~$38", lines = listOf("12 sold, $30-45", "Ask under $15")),
      HudDisplay(layout = "captions", kicker = "CAPTIONS", icon = "captions", accent = "teal",
          lines = listOf("Where is the bathroom?", "It's down the hall on the left.")),
      HudDisplay(layout = "error", headline = "Capture failed", lines = listOf("Glasses camera busy, try again")),
  )
}

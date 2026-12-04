package com.cardscout.glasses

import android.content.Intent
import android.content.pm.PackageManager
import android.os.Bundle
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts.RequestMultiplePermissions
import com.cardscout.glasses.ui.CardScoutRoot
import com.cardscout.glasses.ui.theme.CardScoutTheme

class MainActivity : ComponentActivity() {
  companion object {
    const val EXTRA_CONNECT = "connect_glasses"
    const val EXTRA_ADD_TILE = "add_tile"
  }

  private val hooks: FlavorHooks get() = (application as CardScoutApplication).hooks

  private val permissionsLauncher =
      registerForActivityResult(RequestMultiplePermissions()) { results ->
        val denied = results.filterValues { !it }.keys
        if (denied.isEmpty()) {
          hooks.onAndroidPermissionsGranted(applicationContext)
          hooks.onNewIntent(this, intent)
        } else {
          Toast.makeText(this, "Missing permissions: ${denied.joinToString { it.substringAfterLast('.') }}", Toast.LENGTH_LONG).show()
        }
      }

  override fun onCreate(savedInstanceState: Bundle?) {
    super.onCreate(savedInstanceState)
    // Must run in onCreate: the meta flavor registers an ActivityResult launcher here.
    hooks.onActivityCreated(this)
    enableEdgeToEdge()
    setContent { CardScoutTheme { CardScoutRoot() } }
    voiceLaunch(intent)
  }

  override fun onStart() {
    super.onStart()
    val missing = hooks.androidPermissions.filter { checkSelfPermission(it) != PackageManager.PERMISSION_GRANTED }
    if (missing.isEmpty()) {
      hooks.onAndroidPermissionsGranted(applicationContext)
    } else {
      permissionsLauncher.launch(missing.toTypedArray())
    }
  }

  override fun onNewIntent(intent: Intent) {
    super.onNewIntent(intent)
    setIntent(intent)
    hooks.onNewIntent(this, intent)
    voiceLaunch(intent)
  }

  private fun voiceLaunch(intent: Intent?) {
    if (hooks.isVoiceLaunch(intent)) (application as CardScoutApplication).graph.voiceLaunches.tryEmit(Unit)
    if (intent?.getBooleanExtra(EXTRA_ADD_TILE, false) == true) {
      intent.removeExtra(EXTRA_ADD_TILE)
      requestAddTile()
    }
    if (intent?.getBooleanExtra(EXTRA_CONNECT, false) == true) {
      intent.removeExtra(EXTRA_CONNECT)
      (application as CardScoutApplication).graph.connectRequests.tryEmit(Unit)
      // Stay the top activity: verified on hardware (Dec 2) that the glasses end the session ~2 s after a card shows
      // when CardScout was sent to the background (moveTaskToBack), and keep it when it stays on top (screen off is fine).
    }
  }

  override fun onDestroy() {
    hooks.onActivityDestroyed(this)
    super.onDestroy()
  }

  /** Android's own "Add CardScout to Quick Settings?" prompt (API 33+), so the wearer doesn't have to edit the panel. */
  private fun requestAddTile() {
    if (android.os.Build.VERSION.SDK_INT < 33) return
    val sbm = getSystemService(android.app.StatusBarManager::class.java) ?: return
    sbm.requestAddTileService(
        android.content.ComponentName(this, com.cardscout.glasses.service.GlassesTileService::class.java),
        "CardScout",
        android.graphics.drawable.Icon.createWithResource(this, android.R.drawable.ic_menu_view),
        mainExecutor,
    ) { result -> android.util.Log.i("CardScout", "add tile result: $result") }
  }
}

package com.cardscout.glasses.service

import android.app.PendingIntent
import android.content.Intent
import android.service.quicksettings.TileService
import com.cardscout.glasses.MainActivity

/**
 * "CardScout" in the phone's quick-settings pull-down: one tap opens CardScout on the glasses (works from the lock
 * screen). Meta gives toolkit apps no launcher icon on the glasses themselves, and voice launch needs a release-channel
 * version; this is the quickest way back in after leaving for the glasses home.
 */
class GlassesTileService : TileService() {
  override fun onClick() {
    val i = Intent(this, MainActivity::class.java)
        .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP)
        .putExtra(MainActivity.EXTRA_CONNECT, true)
    val pi = PendingIntent.getActivity(this, 1, i, PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
    if (isLocked) unlockAndRun { startActivityAndCollapse(pi) } else startActivityAndCollapse(pi)
  }
}

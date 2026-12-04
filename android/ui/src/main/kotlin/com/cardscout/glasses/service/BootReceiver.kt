package com.cardscout.glasses.service

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent

/**
 * Starts CardScout's background service when the phone boots (and after an update), so the glasses' "Hey Meta, start
 * CardScout" works without ever opening the app. Only the connectedDevice type starts here: Android doesn't allow a
 * microphone foreground service from boot, and the mic is only opened after a pinch or a voice launch anyway.
 */
class BootReceiver : BroadcastReceiver() {
  override fun onReceive(context: Context, intent: Intent) {
    if (intent.action == Intent.ACTION_BOOT_COMPLETED || intent.action == Intent.ACTION_MY_PACKAGE_REPLACED) {
      GlassesLinkService.start(context, GlassesLinkService.READY)
    }
  }
}

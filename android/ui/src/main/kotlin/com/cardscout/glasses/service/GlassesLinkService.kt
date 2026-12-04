package com.cardscout.glasses.service

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder

/**
 * Keeps CardScout always on: started at boot and kept running, so the glasses session, captions and "Hey Meta, start
 * CardScout" work while the phone is locked in a pocket and the app was never opened. It is a foreground service (type
 * connectedDevice, plus microphone while captions run) with a quiet persistent notification, which stops Android from
 * freezing the app. On start it initializes the glasses SDK and the voice-invocation stream (meta flavor).
 */
class GlassesLinkService : Service() {
  override fun onBind(intent: Intent?): IBinder? = null

  override fun onCreate() {
    super.onCreate()
    val app = application as? com.cardscout.glasses.CardScoutApplication ?: return
    val granted = app.hooks.androidPermissions.all { checkSelfPermission(it) == android.content.pm.PackageManager.PERMISSION_GRANTED }
    if (granted) app.hooks.onAndroidPermissionsGranted(applicationContext)
  }

  private var wakeLock: android.os.PowerManager.WakeLock? = null

  /**
   * Keep the CPU awake while a glasses session is open, as Meta's CameraAccess sample does. Verified on hardware
   * (Dec 2): with the phone's screen off and CardScout in the background, the glasses ended the session within
   * seconds of each card; the foreground service alone did not keep the DAT channels alive.
   */
  private fun setAwake(on: Boolean) {
    if (on && wakeLock?.isHeld != true) {
      wakeLock = getSystemService(android.os.PowerManager::class.java)
          .newWakeLock(android.os.PowerManager.PARTIAL_WAKE_LOCK, "CardScout::GlassesLink")
          .apply { acquire(4 * 60 * 60 * 1000L) }  // backstop; released when the session ends
    } else if (!on) {
      wakeLock?.takeIf { it.isHeld }?.release()
      wakeLock = null
    }
  }

  override fun onDestroy() {
    setAwake(false)
    super.onDestroy()
  }

  override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
    val mic = intent?.getBooleanExtra(EXTRA_MIC, false) == true
    val text = intent?.getStringExtra(EXTRA_TEXT) ?: "Connected to your glasses"
    setAwake(text != READY)  // awake while connected (or captioning), asleep while just waiting for "Hey Meta"
    val type =
        if (mic) ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE or ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE
        else ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE
    startForeground(NOTIFICATION_ID, notification(text), type)
    return START_STICKY
  }

  private fun notification(text: String): Notification {
    val nm = getSystemService(NotificationManager::class.java)
    if (nm.getNotificationChannel(CHANNEL) == null) {
      nm.createNotificationChannel(NotificationChannel(CHANNEL, "Glasses connection", NotificationManager.IMPORTANCE_LOW))
    }
    val open = packageManager.getLaunchIntentForPackage(packageName)?.let {
      PendingIntent.getActivity(this, 0, it, PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
    }
    return Notification.Builder(this, CHANNEL)
        .setContentTitle("CardScout")
        .setContentText(text)
        .setSmallIcon(android.R.drawable.stat_sys_data_bluetooth)
        .setOngoing(true)
        .setContentIntent(open)
        .build()
  }

  companion object {
    private const val CHANNEL = "glasses_link"
    private const val NOTIFICATION_ID = 7
    private const val EXTRA_MIC = "mic"
    private const val EXTRA_TEXT = "text"
    const val READY = "Ready · say “Hey Meta, open Scout”"

    /** Start or update the service; `mic` adds the microphone type (needed to record while locked). */
    fun start(context: Context, text: String, mic: Boolean = false) {
      val i = Intent(context, GlassesLinkService::class.java).putExtra(EXTRA_TEXT, text).putExtra(EXTRA_MIC, mic)
      runCatching { context.startForegroundService(i) }
    }

    fun stop(context: Context) {
      context.stopService(Intent(context, GlassesLinkService::class.java))
    }
  }
}

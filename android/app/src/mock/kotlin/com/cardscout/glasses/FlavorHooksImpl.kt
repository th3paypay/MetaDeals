package com.cardscout.glasses

import android.Manifest

/** mock flavor: simulated glasses only; the Meta DAT SDK is not on the classpath. */
class FlavorHooksImpl(override val defaultBaseUrl: String) : FlavorHooks {
  override val flavorName = "mock"
  override val metaAvailable = false
  override val defaultUseRealGlasses = false
  override val androidPermissions = listOf(Manifest.permission.RECORD_AUDIO)
}

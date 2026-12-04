package com.cardscout.glasses

/** Application; [FlavorHooksImpl] comes from src/mock or src/meta. */
class CardScoutApp : CardScoutApplication() {
  override val hooks: FlavorHooks by lazy { FlavorHooksImpl(BuildConfig.DEFAULT_BASE_URL) }
}

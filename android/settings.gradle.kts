pluginManagement {
  repositories {
    google {
      content {
        includeGroupByRegex("com\\.android.*")
        includeGroupByRegex("com\\.google.*")
        includeGroupByRegex("androidx.*")
      }
    }
    mavenCentral()
    gradlePluginPortal()
  }
}

dependencyResolutionManagement {
  repositoriesMode.set(RepositoriesMode.FAIL_ON_PROJECT_REPOS)
  repositories {
    google()
    // The Meta Wearables DAT SDK (com.meta.wearable:mwdat-*) is on Maven Central; no token needed.
    mavenCentral()
  }
}

rootProject.name = "CardScoutGlasses"

// Pure-JVM module: hardware interfaces, mock hardware, backend API client, HUD logic.
// Its unit tests run on any JVM (including aarch64 Linux without Android build tools).
include(":core")
// Android library: real Meta DAT SDK implementations. Only the `meta` app flavor depends on it.
include(":hardware-meta")
// Android library: Compose UI, view model, settings, phone speech. No Android resources, so it
// also compiles without aapt2.
include(":ui")
// Thin Android application: manifest, resources, `mock` / `meta` product flavors.
include(":app")

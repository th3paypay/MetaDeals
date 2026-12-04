import org.jetbrains.kotlin.gradle.dsl.JvmTarget

// Real Meta Wearables DAT implementations. Kept in its own Android *library* module so that:
//  * only the `meta` app flavor pulls in the SDK, and
//  * it can be compiled without aapt2 (library R classes are generated without aapt2), which lets
//    us type-check every DAT call against the real 1.1.0 artifacts even on aarch64 Linux.
plugins {
  alias(libs.plugins.android.library)
  alias(libs.plugins.kotlin.android)
}

android {
  namespace = "com.cardscout.glasses.hardware.meta"
  compileSdk = 36

  defaultConfig {
    // DAT AARs declare minSdk 29; setCommunicationDevice (HFP routing) needs 31.
    minSdk = 31
    consumerProguardFiles("consumer-rules.pro")
  }

  compileOptions {
    sourceCompatibility = JavaVersion.VERSION_17
    targetCompatibility = JavaVersion.VERSION_17
  }
}

kotlin { compilerOptions { jvmTarget = JvmTarget.JVM_17 } }

dependencies {
  api(project(":core"))
  implementation(libs.mwdat.core)
  implementation(libs.mwdat.camera)
  implementation(libs.mwdat.display)
  implementation(libs.mwdat.inputs)
  implementation(libs.androidx.activity)
  implementation(libs.androidx.exifinterface)
  implementation(libs.kotlinx.coroutines.android)
}

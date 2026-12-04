import java.util.Properties
import org.jetbrains.kotlin.gradle.dsl.JvmTarget

plugins {
  alias(libs.plugins.android.application)
  alias(libs.plugins.kotlin.android)
  alias(libs.plugins.compose.compiler)
}

val localProperties =
    Properties().apply {
      val file = rootDir.resolve("local.properties")
      if (file.exists()) file.inputStream().use { load(it) }
    }

android {
  namespace = "com.cardscout.glasses"
  compileSdk = 36

  defaultConfig {
    applicationId = "com.cardscout.glasses"
    minSdk = 31
    targetSdk = 36
    versionCode = 1
    versionName = "0.1.0"
    testInstrumentationRunner = "androidx.test.runner.AndroidJUnitRunner"
    buildConfigField(
        "String",
        "DEFAULT_BASE_URL",
        "\"" + localProperties.getProperty("cardscout_default_base_url", "http://192.168.1.50:8088") + "\"",
    )
  }

  buildFeatures {
    compose = true
    buildConfig = true
  }

  // mock: simulated glasses only, no Meta SDK on the classpath.
  // meta: Meta Wearables DAT SDK (Maven Central) + the simulated glasses behind a settings toggle.
  flavorDimensions += "hardware"
  productFlavors {
    create("mock") {
      dimension = "hardware"
      applicationIdSuffix = ".mock"
      versionNameSuffix = "-mock"
    }
    create("meta") {
      dimension = "hardware"
      // Developer Mode: both "0" (docs build-integration-android). Release channels: values from
      // Wearables Developer Center, kept out of git in local.properties.
      manifestPlaceholders["mwdat_application_id"] = localProperties.getProperty("mwdat_application_id", "0")
      manifestPlaceholders["mwdat_client_token"] = localProperties.getProperty("mwdat_client_token", "0")
    }
  }

  buildTypes {
    release {
      isMinifyEnabled = false
      proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")
    }
  }

  compileOptions {
    sourceCompatibility = JavaVersion.VERSION_17
    targetCompatibility = JavaVersion.VERSION_17
  }

  packaging { resources { excludes += "/META-INF/{AL2.0,LGPL2.1}" } }
}

kotlin { compilerOptions { jvmTarget = JvmTarget.JVM_17 } }

dependencies {
  implementation(project(":ui"))
  add("metaImplementation", project(":hardware-meta"))

  androidTestImplementation(libs.androidx.test.core)
  androidTestImplementation(libs.androidx.test.runner)
  androidTestImplementation(libs.androidx.test.rules)
  androidTestImplementation(libs.androidx.test.ext.junit)
  androidTestImplementation(libs.junit)
}

package com.cardscout.glasses.hardware.meta

import android.Manifest
import android.app.Activity
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.util.Log
import androidx.activity.ComponentActivity
import androidx.activity.result.ActivityResultLauncher
import com.cardscout.glasses.hardware.Capability
import com.cardscout.glasses.hardware.HardwareError
import com.cardscout.glasses.hardware.HwResult
import com.meta.wearable.dat.core.Wearables
import com.meta.wearable.dat.core.types.DatResult
import com.meta.wearable.dat.core.types.DeviceSessionError
import com.meta.wearable.dat.core.types.Permission
import com.meta.wearable.dat.core.types.PermissionError
import com.meta.wearable.dat.core.types.PermissionStatus
import java.lang.ref.WeakReference
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.withContext

internal const val TAG = "CardScoutMeta"

/**
 * One-time DAT SDK initialization.
 *
 * Verified API: `Wearables.initialize(context): DatResult<Unit, WearablesError>`
 *  - samples/DisplayAccess/.../MainActivity.kt (called after BLUETOOTH/BLUETOOTH_CONNECT granted)
 *  - plugins/mwdat-android/skills/getting-started/SKILL.md "Step 3: Initialize the SDK"
 *  - javap com.meta.wearable.dat.core.Wearables (mwdat-core 1.1.0)
 */
object MetaSdk {
  private val _initialized = MutableStateFlow(false)
  val initialized: StateFlow<Boolean> = _initialized.asStateFlow()

  fun ensureInitialized(context: Context): HwResult<Unit> {
    if (_initialized.value) return HwResult.Ok(Unit)
    if (context.checkSelfPermission(Manifest.permission.BLUETOOTH_CONNECT) != PackageManager.PERMISSION_GRANTED) {
      return HwResult.Err(
          HardwareError.PermissionDenied(Capability.CONNECTION, "Android BLUETOOTH_CONNECT permission not granted"))
    }
    synchronized(this) {
      if (_initialized.value) return HwResult.Ok(Unit)
      val result = Wearables.initialize(context.applicationContext)
      val error = result.errorOrNull()
      // WearablesError.ALREADY_INITIALIZED is fine (e.g. after process-level re-creation).
      if (error != null && error.name != "ALREADY_INITIALIZED") {
        return HwResult.Err(HardwareError.DeviceFailure(Capability.CONNECTION, "Wearables.initialize failed: ${error.description}"))
      }
      _initialized.value = true
    }
    return HwResult.Ok(Unit)
  }
}

/**
 * Bridges Activity-scoped DAT APIs (registration and permission requests both open the Meta AI
 * app) to the non-UI hardware layer. Attach from `Activity.onCreate`.
 */
class MetaActivityBridge {
  private var activityRef: WeakReference<ComponentActivity>? = null
  private var launcher: ActivityResultLauncher<Permission>? = null
  @Volatile private var pending: CompletableDeferred<DatResult<PermissionStatus, PermissionError>>? = null

  val activity: Activity? get() = activityRef?.get()

  /** Must be called in `onCreate` (ActivityResult registration rule). */
  fun attach(activity: ComponentActivity) {
    activityRef = WeakReference(activity)
    // Verified API: Wearables.RequestPermissionContract() : ActivityResultContract<Permission,
    // DatResult<PermissionStatus, PermissionError>> — skills/permissions-registration "Request a
    // permission"; javap 'Wearables$RequestPermissionContract'.
    launcher =
        activity.registerForActivityResult(Wearables.RequestPermissionContract()) { result ->
          pending?.complete(result)
          pending = null
        }
  }

  fun detach(activity: ComponentActivity) {
    if (activityRef?.get() === activity) {
      activityRef = null
      launcher = null
      pending?.cancel()
      pending = null
    }
  }

  /**
   * Handles registration requests initiated from the Meta AI app.
   * Verified API: `Wearables.handleIntent(intent, (RegistrationRequest) -> Unit)` and
   * `RegistrationRequest.continueRegistration(activity)` — docs version-dependencies,
   * "Registration requests from Meta AI"; javap RegistrationRequest.
   */
  fun handleIntent(activity: Activity, intent: Intent?) {
    if (intent == null || !MetaSdk.initialized.value) return
    Wearables.handleIntent(intent) { request ->
      request.continueRegistration(activity).onFailure { error, _ ->
        Log.w(TAG, "continueRegistration failed: ${error.description}")
      }
    }
  }

  /** Returns null if no Activity is attached. */
  suspend fun requestPermission(permission: Permission): DatResult<PermissionStatus, PermissionError>? {
    val l = launcher ?: return null
    val deferred = CompletableDeferred<DatResult<PermissionStatus, PermissionError>>()
    pending = deferred
    withContext(Dispatchers.Main) { l.launch(permission) }
    return deferred.await()
  }
}

/** DeviceSessionError → our error model, with actionable hints (docs: version-dependencies). */
internal fun DeviceSessionError?.toHardwareError(capability: Capability): HardwareError =
    when (this) {
      null -> HardwareError.DeviceFailure(capability, "Unknown DAT session error")
      DeviceSessionError.NOT_REGISTERED ->
          HardwareError.NotConnected(capability, "App is not registered with Meta AI — tap Connect to register")
      DeviceSessionError.NO_ELIGIBLE_DEVICE ->
          HardwareError.NotConnected(
              capability,
              "No eligible glasses (powered on, unfolded, in range, Developer Mode enabled?)")
      DeviceSessionError.CAPABILITY_DENIED ->
          HardwareError.PermissionDenied(
              capability, "Glasses declined this capability (server-side gate or Wearables Developer Center config)")
      DeviceSessionError.DAT_APP_ON_THE_GLASSES_UPDATE_REQUIRED ->
          HardwareError.DeviceFailure(
              capability, "The DAT app on the glasses needs an update (Connect screen → 'Update DAT glasses app')")
      DeviceSessionError.INSUFFICIENT_SDK_VERSION ->
          HardwareError.DeviceFailure(capability, "Glasses no longer support this SDK version — rebuild with a newer mwdat")
      else -> HardwareError.DeviceFailure(capability, "$name: $description")
    }

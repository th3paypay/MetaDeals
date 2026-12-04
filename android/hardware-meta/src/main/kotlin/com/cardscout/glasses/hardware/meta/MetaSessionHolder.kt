package com.cardscout.glasses.hardware.meta

import android.util.Log
import com.cardscout.glasses.hardware.Capability
import com.cardscout.glasses.hardware.HardwareError
import com.cardscout.glasses.hardware.HwResult
import com.meta.wearable.dat.camera.Camera
import com.meta.wearable.dat.camera.addCamera
import com.meta.wearable.dat.camera.removeCamera
import com.meta.wearable.dat.camera.types.AudioCodec
import com.meta.wearable.dat.camera.types.AudioSampleRate
import com.meta.wearable.dat.camera.types.CameraState
import com.meta.wearable.dat.camera.types.StreamConfiguration
import com.meta.wearable.dat.camera.types.StreamState
import com.meta.wearable.dat.camera.types.VideoQuality
import com.meta.wearable.dat.core.Wearables
import com.meta.wearable.dat.core.selectors.AutoDeviceSelector
import com.meta.wearable.dat.core.session.DeviceSession
import com.meta.wearable.dat.core.session.DeviceSessionState
import com.meta.wearable.dat.core.types.DeviceSessionError
import com.meta.wearable.dat.core.types.RegistrationState
import com.meta.wearable.dat.display.Display
import com.meta.wearable.dat.display.addDisplay
import com.meta.wearable.dat.display.removeDisplay
import com.meta.wearable.dat.display.types.DisplayState
import com.meta.wearable.dat.inputs.Inputs
import com.meta.wearable.dat.inputs.addInputs
import com.meta.wearable.dat.inputs.removeInputs
import com.meta.wearable.dat.inputs.types.InputsConfiguration
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withTimeoutOrNull

/**
 * Owns the single DAT [DeviceSession] and the capabilities attached to it (camera, display,
 * inputs), so every hardware component shares one session as BirdSpotter does
 * (samples/BirdSpotter/.../data/dat/DatGlassesSessionRepository.kt).
 *
 * Lifecycle rules followed (skills/session-lifecycle, skills/camera-streaming):
 *  - subscribe to `state`/`errors` BEFORE `start()`;
 *  - add capabilities only once the session is STARTED (else SESSION_IDLE);
 *  - STOPPED is terminal → create a new session;
 *  - `Camera.stop()`/`Stream.stop()` invalidate the instance → `removeCamera()` then add again.
 *
 * VERIFY ON HARDWARE: attaching camera + display + inputs to one session on Ray-Ban Display.
 */
class MetaSessionHolder(private val scope: CoroutineScope) {
  private val mutex = Mutex()
  private var session: DeviceSession? = null
  private val sessionJobs = mutableListOf<Job>()

  private val _state = MutableStateFlow<DeviceSessionState?>(null)
  val state: StateFlow<DeviceSessionState?> = _state.asStateFlow()

  private val _lastError = MutableStateFlow<DeviceSessionError?>(null)
  val lastError: StateFlow<DeviceSessionError?> = _lastError.asStateFlow()

  private val _camera = MutableStateFlow<Camera?>(null)
  val camera: StateFlow<Camera?> = _camera.asStateFlow()

  private var display: Display? = null
  private var cameraHasAudio = false
  private var inputs: Inputs? = null

  /** Returns a STARTED session, creating/starting one if needed. */
  suspend fun ensureStarted(capability: Capability, timeoutMs: Long = 30_000): HwResult<DeviceSession> {
    val target =
        mutex.withLock {
          session?.let { existing ->
            when (existing.state.value) {
              DeviceSessionState.STARTED -> return HwResult.Ok(existing)
              DeviceSessionState.IDLE, DeviceSessionState.STARTING -> return@withLock existing
              // CHANGELOG 1.1.0: DeviceSession.resume() valid only from PAUSED.
              DeviceSessionState.PAUSED -> {
                existing.resume()
                return@withLock existing
              }
              DeviceSessionState.STOPPING, DeviceSessionState.STOPPED -> clearLocked()
            }
          }

          if (Wearables.registrationState.value != RegistrationState.REGISTERED) {
            return HwResult.Err(DeviceSessionError.NOT_REGISTERED.toHardwareError(capability))
          }

          // Prefer a display-capable device (Ray-Ban Display) when one is known.
          // Verified: AutoDeviceSelector(filter = { it.isDisplayCapable() }) —
          // samples/DisplayAccess/.../display/DisplayViewModel.kt sendSampleToDisplay().
          val anyDisplayCapable =
              Wearables.devices.value.any { id -> Wearables.devicesMetadata[id]?.value?.isDisplayCapable() == true }
          val selector = if (anyDisplayCapable) AutoDeviceSelector(filter = { it.isDisplayCapable() }) else AutoDeviceSelector()

          // Verified: Wearables.createSession(selector): DatResult<DeviceSession, DeviceSessionError>
          // — DisplayViewModel.startSession(); javap Wearables.
          val created = Wearables.createSession(selector)
          val newSession =
              created.getOrNull() ?: return HwResult.Err(created.errorOrNull().toHardwareError(capability))
          session = newSession
          _lastError.value = null
          // Subscribe before start() so no transition is missed (skills/session-lifecycle).
          sessionJobs +=
              scope.launch(start = CoroutineStart.UNDISPATCHED) {
                newSession.state.collect { s ->
                  _state.value = s
                  if (s == DeviceSessionState.STOPPED) onSessionStopped(newSession)
                }
              }
          sessionJobs +=
              scope.launch(start = CoroutineStart.UNDISPATCHED) {
                newSession.errors.collect { e ->
                  Log.w(TAG, "DAT session error: ${e.name} ${e.description}")
                  _lastError.value = e
                }
              }
          newSession.start() // fire-and-forget; failures arrive on `errors`
          newSession
        }

    val outcome =
        withTimeoutOrNull(timeoutMs) {
          target.state.first { it == DeviceSessionState.STARTED || it == DeviceSessionState.STOPPED }
        }
    return when (outcome) {
      DeviceSessionState.STARTED -> HwResult.Ok(target)
      null ->
          HwResult.Err(
              HardwareError.Timeout(
                  capability, "Session did not start within ${timeoutMs / 1000}s (${_lastError.value?.description ?: "no error reported"})"))
      else -> HwResult.Err(_lastError.value.toHardwareError(capability))
    }
  }

  /**
   * Camera with a stream config tuned for still capture of a card at arm's length.
   * Verified: `session.addCamera(StreamConfiguration(videoQuality=, frameRate=))` —
   * skills/camera-streaming; javap SessionCameraExtensionsKt / StreamConfiguration.
   * MEDIUM = 504x896; frame rate must be one of 2/7/15/24/30.
   */
  suspend fun ensureCamera(capability: Capability, withAudio: Boolean = false): HwResult<Camera> {
    val s = when (val r = ensureStarted(capability)) {
      is HwResult.Ok -> r.value
      is HwResult.Err -> return r
    }
    return mutex.withLock {
      _camera.value?.let { cam ->
        val usable = cam.state.value != CameraState.STOPPED && cam.stream.state.value != StreamState.CLOSED
        if (usable && (!withAudio || cameraHasAudio)) return@withLock HwResult.Ok(cam)
        s.removeCamera()
        _camera.value = null
      }
      // Audio rides on the camera stream (skills/audio-streaming): the glasses' mic as 16 kHz mono PCM. Verified on
      // hardware that the Bluetooth HFP route only delivers digital silence, so this is the mic path for the glasses.
      val config =
          if (withAudio) StreamConfiguration(audioCodec = AudioCodec.PCM(AudioSampleRate.RATE_16000, 1), videoQuality = VideoQuality.LOW, frameRate = 2)
          // 2 fps: the stream is only kept running so the link doesn't switch mid-look; the photo itself is full size
          // (capturePhoto). MEDIUM/15 starved display cards while it ran; LOW/2 made the photo transfer slow (6-7 s vs
          // 3-4 s), so MEDIUM at the lowest frame rate (hardware, Dec 2).
          else StreamConfiguration(videoQuality = VideoQuality.MEDIUM, frameRate = 2)
      val added = s.addCamera(config)
      cameraHasAudio = withAudio
      val cam = added.getOrNull() ?: return@withLock HwResult.Err(added.errorOrNull().toHardwareError(capability))
      _camera.value = cam
      HwResult.Ok(cam)
    }
  }

  /** Detach the camera (Stream/Camera instances can't be restarted after stop). */
  /** Turn the camera off; true if one was on (the caller then lets its stream wind down before the next use). */
  suspend fun releaseCamera(): Boolean {
    mutex.withLock {
      val s = session ?: return false
      if (_camera.value != null) {
        s.removeCamera().onFailure { e, _ -> Log.w(TAG, "removeCamera: ${e.description}") }
        _camera.value = null
        return true
      }
      return false
    }
  }


  /**
   * Verified: `session.addDisplay()` then wait for `DisplayState.STARTED` before sendContent —
   * DisplayViewModel.attachDisplay(); skills/display-access "Attach Display after the session starts".
   */
  suspend fun ensureDisplay(capability: Capability, timeoutMs: Long = 15_000): HwResult<Display> {
    val s = when (val r = ensureStarted(capability)) {
      is HwResult.Ok -> r.value
      is HwResult.Err -> return r
    }
    val target =
        mutex.withLock {
          display?.let { d ->
            when (d.state.value) {
              DisplayState.STARTED -> return HwResult.Ok(d)
              DisplayState.STARTING -> return@withLock d
              else -> {
                s.removeDisplay()
                display = null
              }
            }
          }
          val added = s.addDisplay()
          val d = added.getOrNull() ?: return HwResult.Err(added.errorOrNull().toHardwareError(capability))
          display = d
          d
        }
    val st = withTimeoutOrNull(timeoutMs) { target.state.first { it == DisplayState.STARTED || it == DisplayState.STOPPED || it == DisplayState.CLOSED } }
    return when (st) {
      DisplayState.STARTED -> HwResult.Ok(target)
      null -> HwResult.Err(HardwareError.Timeout(capability, "Display capability did not reach STARTED"))
      else -> HwResult.Err(HardwareError.DeviceFailure(capability, "Display capability stopped ($st)"))
    }
  }

  /**
   * Verified: `session.addInputs(InputsConfiguration(sources=, consumeBack=))` — docs inputs
   * "Step 2"; javap SessionInputsExtensionsKt / InputsConfiguration.
   */
  suspend fun ensureInputs(capability: Capability, configuration: InputsConfiguration): HwResult<Inputs> {
    val s = when (val r = ensureStarted(capability)) {
      is HwResult.Ok -> r.value
      is HwResult.Err -> return r
    }
    return mutex.withLock {
      inputs?.let { return@withLock HwResult.Ok(it) }
      val added = s.addInputs(configuration)
      val i = added.getOrNull() ?: return@withLock HwResult.Err(added.errorOrNull().toHardwareError(capability))
      inputs = i
      HwResult.Ok(i)
    }
  }

  suspend fun releaseInputs() {
    mutex.withLock {
      val s = session ?: return
      if (inputs != null) {
        s.removeInputs()
        inputs = null
      }
    }
  }

  /** Removes all capabilities and stops the session (skills/display-access "stopDisplaySession"). */
  suspend fun stop() {
    mutex.withLock {
      val s = session ?: return
      if (inputs != null) s.removeInputs()
      if (display != null) s.removeDisplay()
      if (_camera.value != null) s.removeCamera()
      s.stop()
      clearLocked()
      _state.value = DeviceSessionState.STOPPED
    }
  }

  private fun onSessionStopped(stopped: DeviceSession) {
    scope.launch { mutex.withLock { if (session === stopped) clearLocked() } }
  }

  private fun clearLocked() {
    sessionJobs.forEach { it.cancel() }
    sessionJobs.clear()
    session = null
    display = null
    inputs = null
    _camera.value = null
  }
}

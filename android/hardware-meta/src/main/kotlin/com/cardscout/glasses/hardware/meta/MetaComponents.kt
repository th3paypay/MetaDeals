package com.cardscout.glasses.hardware.meta

import android.content.Context
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Matrix
import android.util.Log
import androidx.exifinterface.media.ExifInterface
import com.cardscout.glasses.api.ScanSource
import com.cardscout.glasses.hardware.CameraCapture
import com.cardscout.glasses.hardware.CameraStream
import com.cardscout.glasses.hardware.CapabilitySupport
import com.cardscout.glasses.hardware.CapturedPhoto
import com.cardscout.glasses.hardware.ConnectionManager
import com.cardscout.glasses.hardware.ConnectionStatus
import com.cardscout.glasses.hardware.DeviceStatus
import com.cardscout.glasses.hardware.DeviceStatusSnapshot
import com.cardscout.glasses.hardware.GlassesPermission
import com.cardscout.glasses.hardware.HardwareError
import com.cardscout.glasses.hardware.HwResult
import com.cardscout.glasses.hardware.LinkPhase
import com.cardscout.glasses.hardware.PermissionState
import com.cardscout.glasses.hardware.PermissionsManager
import com.cardscout.glasses.hardware.StreamFrame
import com.cardscout.glasses.hardware.StreamPhase
import com.meta.wearable.dat.camera.Camera
import com.meta.wearable.dat.camera.types.PhotoData
import com.meta.wearable.dat.camera.types.StreamState
import com.meta.wearable.dat.core.Wearables
import com.meta.wearable.dat.core.session.DeviceSessionState
import com.meta.wearable.dat.core.types.ChargingState
import com.meta.wearable.dat.core.types.Device
import com.meta.wearable.dat.core.types.DonState
import com.meta.wearable.dat.core.types.HingeState
import com.meta.wearable.dat.core.types.LinkState
import com.meta.wearable.dat.core.types.Permission
import com.meta.wearable.dat.core.types.PermissionStatus
import com.meta.wearable.dat.core.types.RegistrationState
import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream
import java.io.IOException
import java.nio.ByteBuffer
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.async
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharingStarted
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.emptyFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.flatMapLatest
import kotlinx.coroutines.flow.flowOf
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.shareIn
import kotlinx.coroutines.flow.stateIn
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull

// =================================================================================================
// Connection
// =================================================================================================

/**
 * Registration + session. Verified APIs:
 *  - `Wearables.registrationState: StateFlow<RegistrationState>`, `Wearables.startRegistration(activity)`,
 *    `Wearables.startUnregistration(activity)`, `Wearables.registrationErrorStream`
 *    (samples/DisplayAccess/.../wearables/WearablesRepository.kt)
 *  - session creation: see [MetaSessionHolder].
 * NOT TESTED ON HARDWARE.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class MetaConnectionManager(
    private val context: Context,
    private val scope: CoroutineScope,
    private val holder: MetaSessionHolder,
    private val bridge: MetaActivityBridge,
) : ConnectionManager {
  override val support = CapabilitySupport.SDK_VERIFIED
  private val registering = MutableStateFlow(false)
  private val lastRegistrationError = MutableStateFlow<String?>(null)

  private val registrationState: Flow<RegistrationState?> =
      MetaSdk.initialized.flatMapLatest { ready -> if (ready) Wearables.registrationState else flowOf(null) }

  init {
    scope.launch {
      MetaSdk.initialized.first { it }
      Wearables.registrationErrorStream.collect { lastRegistrationError.value = "${it.name}: ${it.description}" }
    }
  }

  override val status: StateFlow<ConnectionStatus> =
      combine(registrationState, holder.state, holder.lastError, registering, lastRegistrationError) { reg, session, err, isRegistering, regErr ->
            when {
              session == DeviceSessionState.STARTED -> ConnectionStatus(LinkPhase.CONNECTED, detail = "DAT session started")
              session == DeviceSessionState.PAUSED -> ConnectionStatus(LinkPhase.PAUSED, detail = "Paused by glasses (tap temple to resume)")
              session == DeviceSessionState.STARTING || session == DeviceSessionState.IDLE ->
                  ConnectionStatus(LinkPhase.CONNECTING, detail = "Starting DAT session…")
              isRegistering || reg == RegistrationState.REGISTERING ->
                  ConnectionStatus(LinkPhase.REGISTERING, detail = "Approve CardScout in the Meta AI app")
              err != null -> ConnectionStatus(LinkPhase.FAILED, detail = "${err.name}: ${err.description}")
              regErr != null && reg != RegistrationState.REGISTERED -> ConnectionStatus(LinkPhase.FAILED, detail = regErr)
              reg == null -> ConnectionStatus(LinkPhase.DISCONNECTED, detail = "DAT SDK not initialized yet")
              else -> ConnectionStatus(LinkPhase.DISCONNECTED, detail = "Registration: $reg")
            }
          }
          .stateIn(scope, SharingStarted.Eagerly, ConnectionStatus(LinkPhase.DISCONNECTED, detail = "Not connected"))

  override suspend fun connect(): HwResult<Unit> {
    when (val init = MetaSdk.ensureInitialized(context)) {
      is HwResult.Err -> return init
      is HwResult.Ok -> Unit
    }
    if (Wearables.registrationState.value != RegistrationState.REGISTERED) {
      val activity = bridge.activity ?: return HwResult.Err(HardwareError.DeviceFailure(capability, "Open CardScout to register with Meta AI"))
      registering.value = true
      lastRegistrationError.value = null
      try {
        withContext(Dispatchers.Main) { Wearables.startRegistration(activity) }
        val ok = withTimeoutOrNull(180_000) { Wearables.registrationState.first { it == RegistrationState.REGISTERED } }
            ?: return HwResult.Err(HardwareError.Timeout(capability, "Registration not completed in the Meta AI app within 3 minutes"))
        Log.i(TAG, "Registered: $ok")
      } finally {
        registering.value = false
      }
    }
    return when (val r = holder.ensureStarted(capability)) {
      is HwResult.Ok -> HwResult.Ok(Unit)
      is HwResult.Err -> r
    }
  }

  override suspend fun disconnect() = holder.stop()

  /** Removes the app from Meta AI's connected apps (not part of the common interface). */
  suspend fun unregister() {
    holder.stop()
    val activity = bridge.activity ?: return
    withContext(Dispatchers.Main) { Wearables.startUnregistration(activity) }
  }

  /** `Wearables.openDATGlassesAppUpdate(activity)` — docs version-dependencies. */
  fun openDatGlassesAppUpdate(): String? {
    val activity = bridge.activity ?: return "No activity"
    return Wearables.openDATGlassesAppUpdate(activity).errorOrNull()?.description
  }

  /** `Wearables.openFirmwareUpdate(activity)` — docs version-dependencies. */
  fun openFirmwareUpdate(): String? {
    val activity = bridge.activity ?: return "No activity"
    return Wearables.openFirmwareUpdate(activity).errorOrNull()?.description
  }
}

// =================================================================================================
// Permissions
// =================================================================================================

/**
 * Verified: `Wearables.checkPermissionStatus(Permission)` (suspend, DatResult<PermissionStatus,
 * PermissionError>) and `Wearables.RequestPermissionContract` — skills/permissions-registration;
 * javap Wearables / PermissionStatus$Granted / $Denied. Only CAMERA and MICROPHONE exist.
 */
class MetaPermissionsManager(
    private val context: Context,
    private val bridge: MetaActivityBridge,
) : PermissionsManager {
  override val support = CapabilitySupport.SDK_VERIFIED

  override suspend fun check(permission: GlassesPermission): HwResult<PermissionState> {
    MetaSdk.ensureInitialized(context).let { if (it is HwResult.Err) return it }
    val result = Wearables.checkPermissionStatus(permission.toDat())
    val status = result.getOrNull()
        ?: return HwResult.Err(HardwareError.DeviceFailure(capability, "checkPermissionStatus: ${result.errorOrNull()?.description}"))
    return HwResult.Ok(status.toState())
  }

  override suspend fun request(permission: GlassesPermission): HwResult<PermissionState> {
    MetaSdk.ensureInitialized(context).let { if (it is HwResult.Err) return it }
    val result = bridge.requestPermission(permission.toDat())
        ?: return HwResult.Err(HardwareError.DeviceFailure(capability, "No foreground activity to show the Meta AI permission flow"))
    val status = result.getOrNull()
        ?: return HwResult.Err(HardwareError.DeviceFailure(capability, "Permission request failed: ${result.errorOrNull()?.description}"))
    return HwResult.Ok(status.toState())
  }

  private fun PermissionStatus.toState(): PermissionState =
      if (this == PermissionStatus.Granted) PermissionState.GRANTED else PermissionState.DENIED
}

internal fun GlassesPermission.toDat(): Permission =
    when (this) {
      GlassesPermission.CAMERA -> Permission.CAMERA
      GlassesPermission.MICROPHONE -> Permission.MICROPHONE
    }

// =================================================================================================
// Camera photo
// =================================================================================================

/**
 * In-stream still capture (the stable path): ensure Camera + Stream STREAMING, then
 * `stream.capturePhoto()` → `PhotoData.Bitmap | PhotoData.HEIC`, decoded with EXIF rotation and
 * re-encoded as JPEG for upload.
 * Verified against samples/CameraAccess/.../camera/CameraViewModel.kt (capturePhoto,
 * decodePhoto, decodeWithOrientation) and skills/camera-streaming "In-stream photo capture".
 *
 * TODO(hardware): compare quality with the experimental standalone `camera.photo.capturePhoto(
 *  PhotoResolution.FULL, PhotoQuality.HIGH)` path (skills/camera-capture). Its `imageData` format
 *  is undocumented, so it is not used yet.
 * Known issue (docs knownissues): on Ray-Ban Display, display updates are held back while a
 *  capture transfers. We render the HUD only after capture+upload, so expect a delay at most.
 */
/** A still that sends no new bytes for this long has stalled (the SDK's own limit is 30 s; first bytes take 2-11 s). */
private const val STILL_STALL_MS = 20_000L
/** Upper bound for a whole still, even one still trickling in (FULL/HIGH is ~1.2 MB at 20-40 KB/s: ~30-60 s). */
private const val STILL_MAX_MS = 120_000L

class MetaCameraCapture(
    private val context: Context,
    private val holder: MetaSessionHolder,
) : CameraCapture {
  override val support = CapabilitySupport.SDK_VERIFIED

  override suspend fun release() {
    if (burstBusy()) {
      Log.i(TAG, "camera release skipped: stills still on their way")  // stacked scans: a photo is mid-transfer
      return
    }
    burstLock.withLock { closeBurst() }
    holder.releaseCamera()
  }

  /**
   * Full-resolution stills (4032x3024) from the glasses' photo camera, taken back to back: stacked scans fire the next
   * shutter while earlier photos are still on their way. Photos come over Bluetooth Classic only (Meta, DAT discussion
   * #143: "no Wi-Fi transport on Android") at ~20-40 KB/s, so a FULL/HIGH still takes ~40 s to arrive; one photo session
   * stays open while any are pending, and the glasses deliver them in the order they were taken. [onTaken] runs at each
   * shutter (the wearer can move on). The wait is bounded by progress, not a fixed time ([STILL_STALL_MS] without new
   * bytes); on any failure the session closes and a stream frame is used, so a scan never hangs.
   */
  override suspend fun captureStill(onTaken: () -> Unit, fine: Boolean): HwResult<CapturedPhoto> {
    MetaSdk.ensureInitialized(context).let { if (it is HwResult.Err) return it }
    val t0 = System.currentTimeMillis()
    idleClose?.cancel()
    val issued = burstLock.withLock {
      val b = burst ?: openBurst()
      if (b == null) null else {
        val p = Pending(onTaken)
        val waiting = synchronized(b.queue) { b.queue.isNotEmpty().also { b.queue.addLast(p) } }
        val ok = runCatching {
          b.photo.capturePhoto(
              com.meta.wearable.dat.camera.photo.types.PhotoResolution.FULL,
              if (fine) com.meta.wearable.dat.camera.photo.types.PhotoQuality.HIGH
              else com.meta.wearable.dat.camera.photo.types.PhotoQuality.MEDIUM)
        }.isSuccess
        if (!ok) { synchronized(b.queue) { b.queue.remove(p) }; null } else {
          // the shutter fires ~1.1 s after the command (logs, Dec 2); behind another photo there is no progress event
          // of its own yet, so it is announced on time; alone, the first transfer bytes announce it (or 8 s at worst)
          b.scope.launch { kotlinx.coroutines.delay(if (waiting) 1500 else 8000); p.shutter() }
          b to p
        }
      }
    }
    if (issued == null) return streamFallback(onTaken, "the photo session could not start")
    val (b, p) = issued
    val r = withTimeoutOrNull(STILL_MAX_MS * 3) {
      while (!p.done.isCompleted && System.currentTimeMillis() - b.movedAt < STILL_STALL_MS) kotlinx.coroutines.delay(250)
      if (p.done.isCompleted) p.done.await() else null
    }
    if (r == null || r is HwResult.Err) {
      // a stalled or failed photo breaks the in-order matching: start over, this scan uses a stream frame
      burstLock.withLock { if (burst === b) closeBurst() }
      holder.releaseCamera()
      return streamFallback(onTaken, (r as? HwResult.Err)?.error?.toString() ?: "stalled (${b.last?.bytesReceived}/${b.last?.totalBytes} bytes)")
    }
    scheduleIdleClose()
    val data = (r as HwResult.Ok).value.imageData
    val out = toCaptured(data) ?: return HwResult.Err(HardwareError.DeviceFailure(capability, "Could not decode the still photo"))
    Log.i(TAG, "still timing ms: total=${System.currentTimeMillis() - t0} bytes=${data.size} ${out.width}x${out.height}")
    return HwResult.Ok(out)
  }

  private class Pending(val onTaken: () -> Unit) {
    val done = kotlinx.coroutines.CompletableDeferred<HwResult<com.meta.wearable.dat.camera.photo.types.PhotoCaptureData>>()
    @Volatile var taken = false
    fun shutter() { if (!taken) { taken = true; onTaken() } }
  }

  /** One open photo session: stills in capture order; the glasses deliver them in that order. */
  private inner class Burst(val photo: com.meta.wearable.dat.camera.photo.Photo) {
    val scope = kotlinx.coroutines.CoroutineScope(kotlinx.coroutines.SupervisorJob() + Dispatchers.Default)
    val queue = ArrayDeque<Pending>()
    @Volatile var movedAt = System.currentTimeMillis()
    @Volatile var last: com.meta.wearable.dat.camera.photo.types.PhotoTransferProgress? = null

    init {
      scope.launch {
        photo.photoStream.collect { data ->
          movedAt = System.currentTimeMillis()
          synchronized(queue) { queue.removeFirstOrNull() }?.let { it.shutter(); it.done.complete(HwResult.Ok(data)) }
        }
      }
      scope.launch {
        photo.errors.collect { e ->
          synchronized(queue) { queue.removeFirstOrNull() }
              ?.done?.complete(HwResult.Err(HardwareError.DeviceFailure(capability, "photo: ${e.description}")))
        }
      }
      scope.launch {
        photo.transferProgressStream.collect { pr ->
          val prev = last
          if (pr.bytesReceived != prev?.bytesReceived) movedAt = System.currentTimeMillis()
          if (prev == null || pr.bytesReceived < prev.bytesReceived) {  // a new photo started arriving: its shutter fired
            synchronized(queue) { queue.firstOrNull { !it.taken } }?.shutter()
          }
          last = pr
        }
      }
    }

    fun close() {
      synchronized(queue) {
        queue.forEach { it.done.complete(HwResult.Err(HardwareError.DeviceFailure(capability, "photo session closed"))) }
        queue.clear()
      }
      scope.coroutineContext[kotlinx.coroutines.Job]?.cancel()
      runCatching { photo.stop() }
    }
  }

  private val burstLock = kotlinx.coroutines.sync.Mutex()
  private var burst: Burst? = null
  private var idleClose: kotlinx.coroutines.Job? = null
  private val idleScope = kotlinx.coroutines.CoroutineScope(kotlinx.coroutines.SupervisorJob() + Dispatchers.Default)

  private fun burstBusy(): Boolean = burst?.let { b -> synchronized(b.queue) { b.queue.isNotEmpty() } } ?: false

  /** Must hold [burstLock]. */
  private suspend fun openBurst(): Burst? {
    // let a running stream stop before Photo takes the camera (DAT iOS #383: else error 6); no stream, no wait
    if (holder.releaseCamera()) kotlinx.coroutines.delay(750)
    val camera = (holder.ensureCamera(capability) as? HwResult.Ok)?.value ?: return null
    val ready = withTimeoutOrNull(10_000) {
      camera.photo.state.first { it == com.meta.wearable.dat.camera.photo.types.PhotoState.STARTED }
    }
    if (ready == null) {
      Log.w(TAG, "photo did not start (state=${camera.photo.state.value})")
      holder.releaseCamera()
      return null
    }
    return Burst(camera.photo).also { burst = it }
  }

  /** Must hold [burstLock]. */
  private fun closeBurst() {
    burst?.close()
    burst = null
  }

  /** The session closes 15 s after the last photo arrived (a stacked scan within that reuses it, no restart). */
  private fun scheduleIdleClose() {
    idleClose?.cancel()
    idleClose = idleScope.launch {
      kotlinx.coroutines.delay(15_000)
      burstLock.withLock {
        if (!burstBusy() && burst != null) {
          closeBurst()
          holder.releaseCamera()
        }
      }
    }
  }

  private suspend fun streamFallback(onTaken: () -> Unit, why: String): HwResult<CapturedPhoto> {
    Log.w(TAG, "still failed ($why), using a stream frame")
    return capturePhoto().also { onTaken() }
  }

  /** JPEG goes up as-is (the Spark applies its EXIF rotation); anything else (HEIC) is decoded and re-encoded. */
  private suspend fun toCaptured(data: ByteArray): CapturedPhoto? {
    val isJpeg = data.size > 2 && data[0] == 0xFF.toByte() && data[1] == 0xD8.toByte()
    val (jpeg, w, h) = if (isJpeg) {
      val o = BitmapFactory.Options().apply { inJustDecodeBounds = true }
      BitmapFactory.decodeByteArray(data, 0, data.size, o)
      Triple(data, o.outWidth, o.outHeight)
    } else {
      val bmp = withContext(Dispatchers.Default) { decodeWithOrientation(ByteBuffer.wrap(data)) } ?: return null
      val bytes = withContext(Dispatchers.Default) {
        ByteArrayOutputStream().use { out -> bmp.compress(Bitmap.CompressFormat.JPEG, 90, out); out.toByteArray() }
      }
      Triple(bytes, bmp.width, bmp.height)
    }
    return CapturedPhoto(jpeg, w, h, ScanSource.GLASSES, System.currentTimeMillis())
  }

  override suspend fun capturePhoto(): HwResult<CapturedPhoto> {
    MetaSdk.ensureInitialized(context).let { if (it is HwResult.Err) return it }
    val t0 = System.currentTimeMillis()
    val camera = when (val r = holder.ensureCamera(capability)) {
      is HwResult.Ok -> r.value
      is HwResult.Err -> return r
    }
    val t1 = System.currentTimeMillis()
    startStreaming(camera)?.let { return HwResult.Err(it) }
    val t2 = System.currentTimeMillis()

    val result = camera.stream.capturePhoto()
    val t3 = System.currentTimeMillis()
    // The camera stays on (at low quality) until the app calls release(): verified on hardware (Dec 2) that turning it
    // off makes the glasses switch Bluetooth back to low power, and that switch often fails and tears the link down
    // ("failed to switch from MEDIUM to LOW link") right while the answer is on its way.
    val photo = result.getOrNull()
        ?: return HwResult.Err(HardwareError.DeviceFailure(capability, "capturePhoto failed: ${result.errorOrNull()?.description}"))
    val bitmap = withContext(Dispatchers.Default) { decodePhoto(photo) }
        ?: return HwResult.Err(HardwareError.DeviceFailure(capability, "Could not decode photo from glasses"))
    val jpeg = withContext(Dispatchers.Default) {
      ByteArrayOutputStream().use { out ->
        bitmap.compress(Bitmap.CompressFormat.JPEG, 92, out)
        out.toByteArray()
      }
    }
    // where a glasses photo's time goes (camera attach / stream start / capture+transfer / decode+encode)
    Log.i(TAG, "photo timing ms: camera=${t1 - t0} stream=${t2 - t1} capture=${t3 - t2} " +
        "decode=${System.currentTimeMillis() - t3} size=${bitmap.width}x${bitmap.height} kind=${photo::class.simpleName}")
    return HwResult.Ok(CapturedPhoto(jpeg, bitmap.width, bitmap.height, ScanSource.GLASSES, System.currentTimeMillis()))
  }

  /** Returns an error, or null once the stream is STREAMING. */
  private suspend fun startStreaming(camera: Camera): HardwareError? {
    val stream = camera.stream
    if (stream.state.value == StreamState.STREAMING) return null
    if (stream.state.value == StreamState.STOPPED) {
      stream.start().errorOrNull()?.let { return HardwareError.DeviceFailure(capability, "stream.start(): ${it.description}") }
    }
    val reached = withTimeoutOrNull(20_000) { stream.state.first { it == StreamState.STREAMING || it == StreamState.CLOSED } }
    return when (reached) {
      StreamState.STREAMING -> null
      null -> HardwareError.Timeout(capability, "Camera stream did not reach STREAMING (state=${stream.state.value})")
      else -> HardwareError.DeviceFailure(capability, "Camera stream closed")
    }
  }

  private fun decodePhoto(photo: PhotoData): Bitmap? =
      when (photo) {
        is PhotoData.Bitmap -> photo.bitmap
        is PhotoData.HEIC -> decodeWithOrientation(photo.data)
      }

  // Copied in approach from CameraAccess CameraViewModel.decodeWithOrientation: the glasses store
  // orientation in EXIF which BitmapFactory doesn't apply for HEIC.
  private fun decodeWithOrientation(data: ByteBuffer): Bitmap? {
    val buffer = data.duplicate().apply { rewind() }
    val bytes = ByteArray(buffer.remaining())
    buffer.get(bytes)
    val bitmap = BitmapFactory.decodeByteArray(bytes, 0, bytes.size) ?: return null
    val orientation =
        try {
          ByteArrayInputStream(bytes).use { ExifInterface(it).getAttributeInt(ExifInterface.TAG_ORIENTATION, ExifInterface.ORIENTATION_NORMAL) }
        } catch (e: IOException) {
          ExifInterface.ORIENTATION_NORMAL
        }
    val matrix = Matrix()
    when (orientation) {
      ExifInterface.ORIENTATION_ROTATE_90 -> matrix.postRotate(90f)
      ExifInterface.ORIENTATION_ROTATE_180 -> matrix.postRotate(180f)
      ExifInterface.ORIENTATION_ROTATE_270 -> matrix.postRotate(270f)
      ExifInterface.ORIENTATION_FLIP_HORIZONTAL -> matrix.postScale(-1f, 1f)
      ExifInterface.ORIENTATION_FLIP_VERTICAL -> matrix.postScale(1f, -1f)
      else -> return bitmap
    }
    return try {
      Bitmap.createBitmap(bitmap, 0, 0, bitmap.width, bitmap.height, matrix, true)
    } catch (e: OutOfMemoryError) {
      bitmap
    }
  }
}

// =================================================================================================
// Camera stream
// =================================================================================================

/**
 * Verified: `camera.stream.start()`, `.state: StateFlow<StreamState>`, `.videoStream: Flow<VideoFrame>`
 * (VideoFrame: buffer, width, height, presentationTimeUs, isCompressed) — skills/camera-streaming;
 * javap Stream / VideoFrame.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class MetaCameraStream(
    private val context: Context,
    private val scope: CoroutineScope,
    private val holder: MetaSessionHolder,
) : CameraStream {
  override val support = CapabilitySupport.SDK_VERIFIED

  override val phase: StateFlow<StreamPhase> =
      holder.camera
          .flatMapLatest { cam -> cam?.stream?.state ?: flowOf(null) }
          .map { s ->
            when (s) {
              null, StreamState.STOPPED, StreamState.STOPPING, StreamState.CLOSED -> StreamPhase.STOPPED
              StreamState.STARTING, StreamState.STARTED -> StreamPhase.STARTING
              StreamState.STREAMING -> StreamPhase.STREAMING
              StreamState.PAUSED -> StreamPhase.PAUSED
            }
          }
          .stateIn(scope, SharingStarted.Eagerly, StreamPhase.STOPPED)

  override val frames: Flow<StreamFrame> =
      holder.camera
          .flatMapLatest { cam -> cam?.stream?.videoStream ?: emptyFlow() }
          .map { f -> StreamFrame(f.width, f.height, f.presentationTimeUs, f.buffer.remaining(), f.isCompressed) }
          .shareIn(scope, SharingStarted.WhileSubscribed(5_000))

  override suspend fun start(): HwResult<Unit> {
    MetaSdk.ensureInitialized(context).let { if (it is HwResult.Err) return it }
    val camera = when (val r = holder.ensureCamera(capability)) {
      is HwResult.Ok -> r.value
      is HwResult.Err -> return r
    }
    if (camera.stream.state.value == StreamState.STOPPED) {
      camera.stream.start().errorOrNull()?.let {
        return HwResult.Err(HardwareError.DeviceFailure(capability, "stream.start(): ${it.description}"))
      }
    }
    val reached = withTimeoutOrNull(20_000) { camera.stream.state.first { it == StreamState.STREAMING || it == StreamState.CLOSED } }
    return when (reached) {
      StreamState.STREAMING -> HwResult.Ok(Unit)
      null -> HwResult.Err(HardwareError.Timeout(capability, "Stream did not reach STREAMING"))
      else -> HwResult.Err(HardwareError.DeviceFailure(capability, "Stream closed"))
    }
  }

  /** Camera/Stream can't be restarted after stop (skills/camera-streaming "Clean up"). */
  override suspend fun stop() { holder.releaseCamera() }
}

// =================================================================================================
// Device status
// =================================================================================================

/**
 * Verified: `Wearables.devices`, `Wearables.devicesMetadata[id]: StateFlow<Device>`, Device
 * getters (name, linkState, deviceType.description, batteryLevel, chargingState, donState,
 * hingeState, thermalLevel, firmwareInfo, compatibility, isDisplayCapable()) — javap Device;
 * skills/display-access device picker; BirdSpotter deviceInfoStream().
 */
@OptIn(ExperimentalCoroutinesApi::class)
class MetaDeviceStatus(scope: CoroutineScope) : DeviceStatus {
  override val support = CapabilitySupport.SDK_VERIFIED

  override val snapshot: StateFlow<DeviceStatusSnapshot?> =
      MetaSdk.initialized
          .flatMapLatest { ready ->
            if (!ready) flowOf(null)
            else
                Wearables.devices.flatMapLatest { ids ->
                  val flows = ids.mapNotNull { Wearables.devicesMetadata[it] }
                  if (flows.isEmpty()) flowOf(null) else combine(flows) { devices -> pick(devices.toList()) }
                }
          }
          .stateIn(scope, SharingStarted.Eagerly, null)

  /** Prefer the connected + worn pair, then connected, then display-capable (BirdSpotter rank()). */
  private fun pick(devices: List<Device>): DeviceStatusSnapshot? {
    val chosen =
        devices.minByOrNull { d ->
          when {
            d.linkState == LinkState.CONNECTED && d.donState == DonState.DONNED -> 0
            d.linkState == LinkState.CONNECTED -> 1
            d.isDisplayCapable() -> 2
            else -> 3
          }
        } ?: return null
    return DeviceStatusSnapshot(
        name = chosen.name.ifBlank { "Meta glasses" },
        model = chosen.deviceType.description,
        linked = chosen.linkState == LinkState.CONNECTED,
        // 0 is reported while the control channel warms up (BirdSpotter comment) → unknown.
        batteryPercent = chosen.batteryLevel.takeIf { it > 0 },
        charging = when (chosen.chargingState) {
          ChargingState.CHARGING -> true
          ChargingState.NOT_CHARGING -> false
          ChargingState.UNKNOWN -> null
        },
        worn = when (chosen.donState) {
          DonState.DONNED -> true
          DonState.DOFFED -> false
          DonState.UNKNOWN -> null
        },
        hingeOpen = when (chosen.hingeState) {
          HingeState.OPEN -> true
          HingeState.CLOSED -> false
          HingeState.UNKNOWN -> null
        },
        thermal = chosen.thermalLevel.name,
        displayCapable = chosen.isDisplayCapable(),
        firmware = chosen.firmwareInfo,
        compatibility = chosen.compatibility.name,
    )
  }
}

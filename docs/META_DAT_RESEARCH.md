# Meta Wearables Device Access Toolkit (DAT) research for Android

Researched 2026-12-01. **No glasses were available.** Everything below comes from documentation, the
official sample code, and bytecode inspection of the published artifacts. Nothing was run on
hardware.

## Sources used

| Source | What was read |
|---|---|
| Repo `https://github.com/meta/meta-wearables-dat-android` @ commit `73193a6faa0dcd651b12cd8ebb47b9e6dc14bfc4` (2026-11-20), shallow clone | `README.md`, `CHANGELOG.md`, `samples/CameraAccess`, `samples/DisplayAccess`, `samples/BirdSpotter`, `plugins/mwdat-android/skills/*/SKILL.md`, `plugins/mwdat-android/mcp/mockdevice/mockdevice_routes.json` |
| Maven Central AARs `com.meta.wearable:mwdat-{core,camera,display,inputs,mockdevice}:1.1.0` | `classes.jar` inspected with `javap` (JDK 17) to confirm the public class, method and enum names used in our code. `AndroidManifest.xml` checked for `minSdkVersion` |
| Docs (LLM text index of the developer center, v1.1) `https://wearables.developer.meta.com/llms.txt?product=all&version=1.1&document=products/dat` | Setup (`getting-started-toolkit`), `build-integration-android`, `permissions-requests`, `microphones-and-speakers`, `inputs`, `display-overview`, `display-android`, `knownissues`, `version-dependencies`, `manage-projects` |
| Marketing page `https://developers.meta.com/wearables/device-access-toolkit/` | Capability list only |

The human-readable versions of the doc pages are at `https://wearables.developer.meta.com/docs/develop/dat/<page>/`, for
example `https://wearables.developer.meta.com/docs/develop/dat/inputs/`.

## SDK version and artifacts

* **Current version: 1.1.0** (released 2026-11-20, per `CHANGELOG.md`). Maven Central `maven-metadata.xml` lists 0.7.0, 0.8.0, 0.9.0, 1.0.0, 1.0.1, 1.1.0.
* **Repository: Maven Central.** No GitHub Packages and no token. The README says: "published to Maven Central under the `com.meta.wearable` group, so no access token or extra repository definition is required." `mavenCentral()` is enough. Earlier SDK versions used GitHub Packages with a `read:packages` token, so older guides you find online may say otherwise. That no longer applies.
* Coordinates (group `com.meta.wearable`, version `1.1.0`):

| Artifact | Purpose | Status per docs |
|---|---|---|
| `mwdat-core` | `Wearables` entry point, registration, permissions, devices, `DeviceSession` | Stable |
| `mwdat-camera` | `Camera`, `Stream` (video frames, in-stream photo), `Camera.photo` (standalone photo), `Stream.audioStream` | Stream: stable. Standalone photo and in-stream audio: **experimental** (dev and beta release channels only) |
| `mwdat-display` | `Display` capability for **Meta Ray-Ban Display** (FlexBox, text, image, icon, button, video) | Not marked experimental |
| `mwdat-inputs` | `Inputs` capability: touchpad, **Neural Band**, capture and action buttons | **Experimental / beta** |
| `mwdat-motion` | IMU samples (glasses or Neural Band) | Experimental |
| `mwdat-speech` | On-glasses speech-to-text | Experimental |
| `mwdat-mockdevice` | MockDeviceKit simulated glasses | Testing |

* `minSdkVersion` in every AAR manifest is **29**. The samples use `minSdk = 31`, `compileSdk = 36`, `targetSdk = 36`, Kotlin **2.2.21** (docs: "Android apps need Kotlin 2.2 or later"), AGP 8.11.1, Gradle 8.14.1, JDK 17 (`samples/DisplayAccess/gradle/libs.versions.toml`, `app/build.gradle.kts`).
* Transitive dependencies of `mwdat-core` (from its POM) include fbjni, soloader, `androidx.security:security-crypto`, tink, protobuf-javalite, okhttp 4.10.0, and kotlinx-coroutines 1.11.0.
* "Experimental" APIs carry the `com.meta.wearable.dat.annotations.Unpublishable` annotation. It is **not** a Kotlin `@RequiresOptIn` annotation, so no opt-in is needed to compile. Such apps cannot ship to the production release channel.

## Credentials and accounts

* **To build:** none. Maven Central is public.
* **To run in Developer Mode:** set the manifest placeholders `mwdat_application_id = "0"` and `mwdat_client_token = "0"` (`build-integration-android`: "If you are using Developer Mode, set both values to `0`"). Developer Mode must be enabled in the Meta AI app.
* **To run without Developer Mode (beta or production):** an `APPLICATION_ID` and `CLIENT_TOKEN` from a project in Wearables Developer Center (`https://wearables.developer.meta.com/`). Beta capabilities (Inputs, standalone photo, in-stream audio) must be enabled for the project there. Camera and microphone need a written justification in the project's **Permissions** tab (`manage-projects`).
* Only one third-party app can be registered at a time in Developer Mode (`permissions-requests`).

## Capability matrix

Legend: **Supported** means a public API exists and our code calls it (signature checked with `javap` against 1.1.0). It is still **untested on hardware**.

| Capability | SDK support | Evidence | Our implementation (`hardware/meta/`) |
|---|---|---|---|
| Discovery, registration, connection | **Supported.** `Wearables.initialize(context)`, `Wearables.startRegistration(activity)`, `Wearables.registrationState: StateFlow<RegistrationState>`, `Wearables.devices`, `Wearables.devicesMetadata[id]`, `Wearables.createSession(AutoDeviceSelector(...))`, `DeviceSession.start()/stop()/state/errors` | `samples/DisplayAccess/.../wearables/WearablesRepository.kt`, `display/DisplayViewModel.kt` (`startSession`), skill `getting-started` | `MetaConnectionManager`, `MetaSessionHolder` |
| Permissions | **Supported** for `Permission.CAMERA` and `Permission.MICROPHONE` only. `Wearables.checkPermissionStatus(p)` (suspend) and `Wearables.RequestPermissionContract()` (ActivityResult; opens Meta AI) | skill `permissions-requests`, `javap Wearables$RequestPermissionContract` | `MetaPermissionsManager` |
| Device status | **Supported.** `Device.batteryLevel`, `chargingState`, `donState`, `hingeState`, `thermalLevel`, `linkState`, `compatibility`, `firmwareInfo`, `isDisplayCapable()` | `javap com.meta.wearable.dat.core.types.Device`, `BirdSpotter/.../DatGlassesSessionRepository.kt` (`deviceInfoStream`) | `MetaDeviceStatus` |
| Camera photo | **Supported** in two ways: (a) `camera.stream.capturePhoto()` (suspend) gives `PhotoData.Bitmap` or `PhotoData.HEIC` while streaming, which is stable; (b) `camera.photo.capturePhoto(PhotoResolution, PhotoQuality)` gives `photoStream: PhotoCaptureData(imageData: ByteArray)`, which is **experimental**. The image format of `imageData` is not documented. | `CameraAccess/.../camera/CameraViewModel.kt` (`capturePhoto`, `decodeWithOrientation`), skills `camera-streaming`, `camera-capture` | `MetaCameraCapture` uses (a), the stable path, and transcodes to JPEG. (b) is left as a TODO |
| Camera video stream | **Supported.** `session.addCamera(StreamConfiguration(videoQuality, frameRate, compressVideo, audioCodec))` and `camera.stream.start()`, `videoStream: Flow<VideoFrame>`, `state: StateFlow<StreamState>`. Qualities are HIGH 720x1280, MEDIUM 504x896 and LOW 360x640. Frame rates are 2, 7, 15, 24 or 30. | skill `camera-streaming`, `javap Stream` | `MetaCameraStream` |
| Microphone / audio | **Not through a DAT "audio" API.** The docs (`microphones-and-speakers`) say: "Device audio uses two Bluetooth profiles". **HFP** (bidirectional, mono 16/8 kHz) is used for the mic, via standard Android `AudioManager.setCommunicationDevice(TYPE_BLUETOOTH_SCO)` and `MODE_IN_COMMUNICATION`. **A2DP** is output only. Separately, an **experimental** in-band PCM path exists: `StreamConfiguration(audioCodec = AudioCodec.PCM(AudioSampleRate.RATE_16000, 1))` and `stream.audioStream`. There is also an experimental on-glasses `mwdat-speech` transcription capability. | `microphones-and-speakers` doc, skills `audio-streaming`, `speech` | `MetaAudioIO` uses HFP routing via Android `AudioManager` and `AudioRecord`. Whether Android `SpeechRecognizer` honours the SCO route is **unclear** and has to be tested on hardware |
| Display output (Ray-Ban Display) | **Supported for third-party apps.** `session.addDisplay()`, then wait for `DisplayState.STARTED`, then `display.sendContent { flexBox { text(...); icon(...); image(...); button(...) } }` and `display.clearDisplay()`. Each `sendContent` replaces the whole screen. The display is 600x600. There are three text presets (`HEADING`, `BODY`, `META`) and two text colours (`PRIMARY`, `SECONDARY`). **There is no arbitrary colour API**, so green, amber and red accents cannot be drawn as colours. You get `FlexBoxBackground.NONE/CARD` and a fixed `IconName` set. Device selection uses `AutoDeviceSelector(filter = { it.isDisplayCapable() })`. The DAT app must be installed on the glasses: the Meta AI app does this when Developer Mode is enabled, with the glasses **worn** and battery above 10%. | `display-overview`, `display-android`, `samples/DisplayAccess/.../DisplayViewModel.kt`, skill `display-access`, `javap FlexBoxScope/TextColor/IconName` | `MetaDisplayRenderer` maps our `Display` JSON onto FlexBox, text and icon. The accent becomes an icon (`CHECKMARK_CIRCLE`, `EXCLAMATION_TRIANGLE`, `X`, `I_CIRCLE`) because the SDK has no colour API |
| Neural Band input | **Supported (experimental / beta).** `session.addInputs(InputsConfiguration(sources, consumeBack))`, `inputs.events: Flow<InputEvent>`. `InputSource.NEURAL_BAND` carries discrete band input (`Nav`, `Select`). `InputSource.NEURAL_BAND_DRAG` carries `Drag(action, x, y, dx, dy)`. Raw EMG or muscle data is **not** exposed ("Inputs reports interactions, not raw sensor signal"). Inputs must be enabled for the app in Wearables Developer Center. There is no runtime `Permission`. | `inputs` doc, `javap InputSource` (CAPTOUCH, NEURAL_BAND, CAPTURE_BUTTON, ACTION_BUTTON, NEURAL_BAND_DRAG, UNKNOWN), BirdSpotter `attachInputsIfNeeded` | `MetaNeuralBandInput` subscribes to NEURAL_BAND, CAPTOUCH, CAPTURE_BUTTON and ACTION_BUTTON (not NEURAL_BAND_DRAG, see caveats) |
| Neural Band pairing | **Not an SDK concern.** It is done in the Meta AI app. The DAT docs do not describe the pairing steps. | not covered anywhere in the DAT docs | n/a |

### Caveats from the docs that affect this app

* **Capture and display interference (known issue, Dev and Beta):** "When a capture is transferred from Meta Ray-Ban Display glasses to your app integration, Device Access Toolkit updates are held back and applied as batches *after* the capture transfers. Workaround: Do not combine capture with display capabilities." (`knownissues`). Our flow captures first and renders the HUD after the upload returns, so the batching should only delay the HUD. **This must be verified on hardware.** If it misbehaves, we may need to remove the display capability during capture.
* **Double-press of the capture button** arrives as `SHORT_PRESS` followed by `DOUBLE_PRESS` (known issue). `InputActionMapper` buffers `SHORT_PRESS` for 450 ms (unit tested in core).
* **`Back` is not delivered by real glasses yet** (`inputs`, "Current limitations").
* **Reserved touchpad gestures:** while a session runs without interactive display content, a single tap pauses or resumes the session and a tap-and-hold **stops** it (`inputs`).
* **Subscribing to `NEURAL_BAND_DRAG` and `NEURAL_BAND` consumes them.** The glasses route those gestures to the app instead of the system. BirdSpotter deliberately leaves the band out so it can still scroll display cards (comment in `DatGlassesSessionRepository.attachInputsIfNeeded`). We request `NEURAL_BAND` (pinch = scan) but not `NEURAL_BAND_DRAG`.
* **Doff and don breaks inputs** with Wear Detection on (known issue). The workaround is to re-add Inputs on `donState == DONNED`. This is a TODO in `MetaNeuralBandInput`.
* **Beta capabilities do not resume after a session pause** (known issue).
* **Versions:** SDK 1.1.0 requires Meta AI app V292 and glasses firmware V130 or later (`version-dependencies`). Session errors to handle separately: `DAT_APP_ON_THE_GLASSES_UPDATE_REQUIRED` (call `Wearables.openDATGlassesAppUpdate(activity)`), `INSUFFICIENT_SDK_VERSION`, `DWA_UNAVAILABLE`, `DWA_OUT_OF_STU_RANGE`, `CAPABILITY_DENIED` (a server-side per-user gate) and `NOT_REGISTERED`.
* Firmware v128 OTA breaks camera capture until the glasses are rebooted (known issue).

## Unclear or unverified (needs hardware)

1. Whether Android's `SpeechRecognizer` (Google's recognizer service) records from the Bluetooth SCO device after `setCommunicationDevice`. The documented HFP path is for `AudioRecord` in the app process. The fallback is the experimental DAT `mwdat-speech` or in-stream PCM fed to our own recognizer. Both are TODOs.
2. The real output format of `PhotoData` on Ray-Ban Display: Bitmap or HEIC. Our code handles both.
3. Whether the Display capability and the Camera capability can be attached to the **same** `DeviceSession` at once on Ray-Ban Display. The samples never do this: DisplayAccess has no camera, and BirdSpotter attaches camera, inputs and display to one session, which suggests yes. Mark as **verify**.
4. Whether `isDisplayCapable()` is true for the specific firmware we receive.
5. `CAPABILITY_DENIED` gating: whether our account gets display and inputs access in Developer Mode.

## Testing without hardware

`mwdat-mockdevice` (`MockDeviceKit.getInstance(ctx).enable()`, `pairGlasses(GlassesModel.META_RAYBAN_DISPLAY)`, `glasses.services.input.navDown()`, `MockDisplayKit.createPreviewView(context)`) simulates the SDK in-process. Our app has its **own** `hardware/mock` layer, which is SDK-free so the `mock` flavor builds without any Meta artifacts. Using MockDeviceKit inside the `meta` flavor is a sensible next step (TODO), because it would exercise the real `meta/` code paths without glasses.

## Integration checklist (as implemented)

* `AndroidManifest.xml` (meta flavor) declares `BLUETOOTH`, `BLUETOOTH_CONNECT`, `INTERNET`, `RECORD_AUDIO` and `MODIFY_AUDIO_SETTINGS`, the `com.meta.wearable.mwdat.APPLICATION_ID` and `CLIENT_TOKEN` meta-data from placeholders, the callback scheme `cardscout`, and `ANALYTICS_OPT_OUT=true`.
* `Wearables.initialize(context)` runs after Android Bluetooth permissions are granted, as in the DisplayAccess `MainActivity`.
* `Wearables.handleIntent(intent, ...)` is called in `onCreate` and `onNewIntent` (`version-dependencies`: "Registration requests from Meta AI").

## Input gestures used by the app (and what is unverified)

| Gesture (per product spec) | DAT event we rely on | Status |
|---|---|---|
| Pinch, which captures | `InputEvent.Select` with `source == NEURAL_BAND` | Documented: NEURAL_BAND produces `Nav` and `Select` (`inputs` doc, "Input sources") |
| Double pinch, which dismisses | **No such event in DAT 1.1.0.** We synthesize it from two `Select`s within 400 ms (`InputActionMapper`) | ⚠️ Unverified. The band may not emit two Selects, or the system may consume them |
| Swipe left/right, which pages through `display_pages` | `InputEvent.Nav(LEFT/RIGHT)` from NEURAL_BAND | Documented. The direction can be inverted by the wearer's device settings |
| Capture button | `InputEvent.Capture(SHORT_PRESS / HOLD / DOUBLE_PRESS)` | Documented. The double-press known issue is handled by a 450 ms debounce |

## Implementation and verification status (2026-12-01)

Module layout (`android/`):

* `:core` is pure Kotlin/JVM. It holds the hardware interfaces, the full **mock** implementation, the backend API client (OkHttp + kotlinx.serialization), HUD formatting, and input-to-action mapping.
* `:hardware-meta` is an Android library containing the **real DAT** implementations. Only the `meta` app flavor depends on it.
* `:ui` is an Android library containing the Compose UI, view model, DataStore settings and phone `SpeechRecognizer`.
* `:app` is a thin application module with the manifest, resources, the `mock` and `meta` product flavors, and the instrumented `HardwareAcceptanceTest`.

Verified locally on aarch64 Linux (JDK 17 Temurin, Android SDK platform 36):

* `./gradlew :core:test`: **50 tests, 0 failures** (mock layer, API client against MockWebServer, JSON parsing, HUD formatter, input mapper).
* `./gradlew :hardware-meta:compileDebugKotlin`: **compiles against the real `com.meta.wearable:mwdat-*:1.1.0` from Maven Central**. Every DAT call in `hardware/meta/` type-checks.
* `:ui:compileDebugKotlin` and manifest merging for both flavors succeed. The app-module Kotlin (flavor hooks and `HardwareAcceptanceTest`) was type-checked by compiling it in a scratch library module.
* **Not possible locally:** `:app:assemble*` stops at `processMetaDebugResources` because aapt2 is an x86-64 binary ("Exec format error"). Use the CI example or an x86-64 machine.
* **Nothing has run on glasses.**

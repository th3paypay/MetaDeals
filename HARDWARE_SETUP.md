# Hardware setup checklist: Meta Ray-Ban Display + Neural Band

Work through this when the glasses arrive.

**Verified on real hardware (2026-12-02, Ray-Ban Display 004M + Neural Band, Galaxy S26 Ultra, Android 17, Meta AI V300):**
registration, session, display, camera capture, auto-reconnect (~3 s), foreground service, and Neural Band pinch
via display buttons: pinch on Look -> glasses photo -> Spark -> answer on the display in ~9 s (Spark 3 s).
Gotchas found: (1) put a `button(..., actionRole = ActionRole.PRIMARY)` on every card, because a pinch with nothing clickable
makes the glasses end the session; (2) do NOT subscribe to `InputSource.NEURAL_BAND`, or it steals pinches from the
display's buttons; (3) the glasses' screen reader turns the first pinch into "read aloud", so turn it off;
(4) the HFP mic returned digital silence (open).

Previous note: The `meta/` code compiles against the real Meta Wearables Device Access Toolkit (DAT)
1.1.0 artifacts, and every API it calls was checked against the official samples, docs, and
bytecode (see `docs/META_DAT_RESEARCH.md`). It has never run on glasses.

Legend:

* ⚠️ **SDK-dependent**: relies on a capability that is experimental, server-gated, or not
  verified. It may simply not work for our account or firmware.
* 👤 **Manual**: needs a person, an account action, or physical interaction.

Docs root: https://wearables.developer.meta.com/docs/develop/dat/ (LLM-readable index:
https://wearables.developer.meta.com/llms.txt).

---

## 0. Versions to have on hand

| Item | Minimum for DAT 1.1.0 | Source |
|---|---|---|
| Meta AI app (Android) | **V292** | https://wearables.developer.meta.com/docs/develop/dat/version-dependencies/ |
| Meta Ray-Ban Display firmware | **V130** | same |
| Android phone | Android 10+ (SDK minSdk 29). Our app uses **minSdk 31**, so Android 12+ | AAR manifests / `android/app/build.gradle.kts` |
| Build host | JDK 17, Android SDK platform 36, **x86-64** (aapt2) | `android/.github-workflows-example/build.yml` |

## 1. Accounts 👤

- [ ] Create or sign in to a **Meta Wearables Developer Center** account: https://wearables.developer.meta.com/
      Known issue: if you are logged in at developers.meta.com (Horizon), log out first or WDC links may error (https://wearables.developer.meta.com/docs/develop/dat/knownissues/).
- [ ] Create an organization: https://wearables.developer.meta.com/docs/develop/dat/onboarding-and-organization-management/
- [ ] *(Only needed for release-channel or beta testing, not for Developer Mode)* Create a project → **Configuration** → Android app details → copy the **Application ID** and **Client token** into `android/local.properties` as `mwdat_application_id=` / `mwdat_client_token=` (https://wearables.developer.meta.com/docs/develop/dat/manage-projects/).
      - [ ] **Permissions** tab: add a justification for **camera** and **microphone**.
      - [ ] ⚠️ Enable the beta capabilities we use: **Inputs** (Neural Band), plus standalone photo capture or audio streaming if we adopt them later. Inputs "must have Inputs enabled for it in Wearables Developer Center" (`plugins/mwdat-android/skills/inputs/SKILL.md` in the SDK repo).
- [ ] No GitHub token is needed. The SDK (`com.meta.wearable:mwdat-*:1.1.0`) is on **Maven Central**. Older guides that mention GitHub Packages and `read:packages` are out of date.

## 2. Glasses, Meta AI app, Developer Mode 👤

Source: https://wearables.developer.meta.com/docs/develop/dat/getting-started-toolkit/

- [ ] Install or update the **Meta AI** app on the Android phone (Play Store: `com.facebook.stella`) to **V292+**.
- [ ] Charge the glasses above 10%. DAT app installation fails below 10% (known issue).
- [ ] Pair the glasses in the Meta AI app and finish its onboarding.
- [ ] Update the glasses firmware to **V130+**. Check it in Meta AI → Devices tab → select glasses → gear icon → **General → About → Version**. If you hit the v128 OTA, **reboot the glasses** because camera capture is broken until then (known issue).
- [ ] **Enable Developer Mode** (exact steps from the docs):
  1. In the Meta AI app go to **Settings → App Info**, then tap the **App version** number **five times**.
  2. Turn on the **Developer Mode** toggle.
  3. Tap **Enable** to confirm.
- [ ] **Install the DAT app on the glasses** (needed for Display). **Put the glasses on first.** With Developer Mode on, press the **install** button in the same screen. It takes about 5–10 s, so keep Meta AI open (https://wearables.developer.meta.com/docs/develop/dat/display-overview/).
- [ ] 👤 **Pair the Meta Neural Band** in the Meta AI app, following its in-app prompts. *The DAT docs do not cover band pairing. We have no verified steps, so follow Meta's consumer instructions.*
- [ ] Confirm the glasses also appear as a **Bluetooth audio / headset device** in Android Settings → Connected devices. The microphone path uses Bluetooth **HFP** (https://wearables.developer.meta.com/docs/develop/dat/microphones-and-speakers/). ⚠️ We have not verified that Meta AI pairing alone exposes the HFP profile to other apps.
- Note: in Developer Mode only **one** third-party DAT app can be registered at a time. Registering CardScout unregisters any other (https://wearables.developer.meta.com/docs/develop/dat/permissions-requests/).
- Note: Developer Mode can reset after app or firmware updates. Re-check it if registration suddenly stops working.

## 3. Build machine

- [x] **Option D, on the DGX Spark itself (what we use):** `scripts/build_android.sh meta`. Google's x86-64 aapt2 runs
  under QEMU user-mode emulation with an x86 glibc sysroot. Everything is unpacked from Ubuntu 24.04's own packages
  (`qemu-user-static` arm64, `libc6` + `libgcc-s1` amd64, verified against Ubuntu's GPG-signed archive index) into
  `~/.local/opt`, with no sudo and no system changes. A full meta build takes about a minute. The app's default backend is the
  Spark's Tailscale address (`cardscout_default_base_url` in `android/local.properties`), so it works on cellular too.
- [x] **adb on the Spark:** Ubuntu's arm64 `adb` (+ its android-lib* packages), unpacked the same way, at `~/.local/bin/adb`.
  Use Wireless debugging (phone and Spark on the same Wi-Fi, or over Tailscale after `adb tcpip`).

Other options (x86 machines):

- [ ] **Option A, x86-64 laptop with Android Studio** (Ladybug or newer, bundled JDK 17): open `android/`, let it sync, and select the build variant **`metaDebug`**.
- [ ] **Option B, command line on x86-64:** install JDK 17 and the Android SDK cmdline-tools, then `sdkmanager "platforms;android-36" "build-tools;35.0.0" "platform-tools"`. Create `android/local.properties` from `local.properties.example` (`sdk.dir=…`).
- [ ] **Option C, CI:** copy `android/.github-workflows-example/build.yml` to `.github/workflows/android.yml` and download the APK artifacts.
- On the DGX itself you can still run `cd android && ./gradlew :core:test` (JDK 17 at `~/.local/opt/jdk17`, SDK at `~/.local/opt/android-sdk`).

## 4. Build and install the app (meta flavor)

```bash
cd android
./gradlew :app:assembleMetaDebug :app:assembleMetaDebugAndroidTest
adb install -r app/build/outputs/apk/meta/debug/app-meta-debug.apk
# or: ./gradlew :app:installMetaDebug
```

- `mock` flavor (`com.cardscout.glasses.mock`): simulated glasses only, no Meta SDK. Install it alongside the meta build for UI work.
- `meta` flavor (`com.cardscout.glasses`): real DAT SDK. **Connect → "Use real glasses"** toggles between the real device and the simulator.

## 5. App permissions and registration 👤

- [ ] Launch CardScout and grant the Android permissions **Nearby devices (BLUETOOTH_CONNECT)** and **Microphone**. `Wearables.initialize()` runs after BLUETOOTH_CONNECT is granted.
- [ ] **Settings**: set the base URL (presets: LAN `http://192.168.1.50:8088`, Tailscale `http://100.64.0.10:8088`), paste the **device token** from the admin dashboard, then **Save → Test connection**. Expect `✔ Backend OK`.
- [ ] **Connect** tab → **Connect**. The Meta AI app opens: approve CardScout. The status should go REGISTERING → CONNECTING → CONNECTED.
      If you see `DAT_APP_ON_THE_GLASSES_UPDATE_REQUIRED`, tap **Update DAT glasses app**. If you see `NO_ELIGIBLE_DEVICE`, make sure the glasses are on, unfolded, worn and in range, and that Developer Mode is enabled.
- [ ] **Glasses permissions → CAMERA → Request** and **MICROPHONE → Request**. Meta AI opens; choose **Allow always**.

## 6. Per-capability checks (Connect tab → "Capability checks")

Run each check and note the result line. The same checks run automatically in section 8.

| # | Capability | How to check | Expected | Risk |
|---|---|---|---|---|
| 6.1 | Device status | Device status card | Name, model "Meta Ray-Ban Display", battery %, Worn=true, Display capable=true | low |
| 6.2 | Camera photo | **Photo** chip | `✔ photo WxH, N KB`; the photo appears on the Scan tab. Check that orientation is upright (HEIC EXIF rotation path) | ⚠️ the Bitmap/HEIC format is unknown until tested |
| 6.3 | Camera stream | **Stream 5s** | `✔ stream: ~75 frames in 5 s (504x896)` (MEDIUM, 15 fps) | low |
| 6.4 | Mic / audio | **Mic level**, then speak | Level above −50 dBFS and route name containing the glasses' name | ⚠️ HFP is routed with Android APIs and is not a DAT feature. The SCO device may not be the glasses |
| 6.5 | Voice → backend | Scan tab → **Voice command**, say "asking price forty dollars" | The asking price field becomes 40 and the HUD shows the backend message | ⚠️ **unverified** whether Android `SpeechRecognizer` records from the glasses' SCO route. If it uses the phone mic, see the research doc TODO (DAT `mwdat-speech` or in-stream PCM) |
| 6.6 | Display | **Display** chip | "Display test" appears **on the glasses**. Confirm visually | ⚠️ server-gated (`CAPABILITY_DENIED`) is possible. The accent is shown as an icon because the SDK has no colours |
| 6.7 | Neural Band | **Start input**, then pinch and swipe | "Select from NEURAL_BAND" / "Nav RIGHT from NEURAL_BAND" in *Recent input events* | ⚠️ experimental. Must be enabled in WDC. After taking the glasses off and on, inputs may stop (known issue; reconnect) |
| 6.8 | Double pinch | Pinch twice quickly | The HUD is dismissed | ⚠️ **synthesized** from two `Select` events. DAT has no double-pinch event, so this may not work |
| 6.9 | Paging | After a scan, swipe left/right on the band | The HUD moves through pages 1/5…5/5 | ⚠️ the swipe direction mapping depends on the wearer's device settings |
| 6.10 | Capture button | Short press | Starts a scan (after a 450 ms debounce) | ⚠️ known issue: a double press arrives as SHORT then DOUBLE |

## 7. Backend connectivity (DGX Spark)

- [ ] On the same Wi-Fi: `http://192.168.1.50:8088/api/v1/health` should return `{"status":"ok"}` (Settings → Test connection).
- [ ] Off-LAN: install Tailscale on the phone and use `http://100.64.0.10:8088`.
- Cleartext HTTP is allowed (`usesCleartextTraffic="true"`) because both URLs are plain HTTP.

## 8. Instrumented acceptance test

`android/app/src/androidTest/kotlin/com/cardscout/glasses/HardwareAcceptanceTest.kt` has one test per
capability: t1 connection and device status, t2 permissions, t3 photo, t4 stream frames, t5 mic
level, t6 display render, t7 Neural Band event, t8 backend round trip. Against the simulator,
every test **skips with a reason**.

```bash
cd android
./gradlew :app:connectedMetaDebugAndroidTest \
  -Pandroid.testInstrumentationRunnerArguments.class=com.cardscout.glasses.HardwareAcceptanceTest \
  -Pandroid.testInstrumentationRunnerArguments.hardware=meta \
  -Pandroid.testInstrumentationRunnerArguments.baseUrl=http://192.168.1.50:8088 \
  -Pandroid.testInstrumentationRunnerArguments.deviceToken=<token>
# in another terminal, follow the prompts (speak / pinch / approve in Meta AI):
adb logcat -s HardwareAcceptance
```

👤 Several steps need you: approve registration and permissions in Meta AI (t1, t2), speak (t5),
look at the display (t6), and pinch (t7). t3 saves the photo to
`/sdcard/Android/data/com.cardscout.glasses/files/acceptance_photo.jpg` (`adb pull` it).
A green t6 only means the SDK accepted the content, so confirm by eye.

## 9. Real-world scan test 👤

- [ ] Put a known card (e.g. Charizard 4/102) on a table in good light, about 30–40 cm away.
- [ ] Scan tab: asking price `380`, optional hint, condition `LP`.
- [ ] Pinch (or press the capture button). The HUD shows "Capturing…", then "Analyzing…", then the result page 1/5. Swipe through all 5 pages.
- [ ] Check the phone's Result tab: card identity, confidence, prices (fixture prices flagged), offer, and verdict.
- [ ] Voice: hold the capture button and say "next page", then "history".
- [ ] Repeat in poor light and at an angle, and record the identification failure rate.
- [ ] ⚠️ Watch for display lag right after capture. Known issue: on Ray-Ban Display, display updates are held back while a capture transfers. If the HUD freezes or flickers, file a bug and try removing the display capability during capture.

## 9a. Binder page / table at a show 👤

- [ ] Look at a binder page (or a table of cards) and say "scan the binder". Check that the HUD shows "N cards · $total" with the most valuable cards by position (R1C3 = row 1, column 3).
- [ ] Unverified on hardware: how many cards a single 720×1280 glasses frame can resolve. Expect a full 3×3 page to work at arm's length. For a large table, scan in sections.

## 9b. eBay listing from the glasses 👤

- [ ] After a real-world scan, say "list it". Check that the glasses show the preview: title, price, floor, condition, shipping, net, "Say APPROVE".
- [ ] Say "cancel" once to confirm nothing reaches eBay. The phone app's Details should show no item ID.
- [ ] For the first real listing, use a low-value card. Say "approve", then check the item link the HUD shows (`https://www.ebay.com/itm/<id>`) in the eBay app.
- [ ] Unverified on hardware: whether the speech recognizer hears "approve" reliably through the glasses mic. The phone simulator's APPROVE button is the fallback.

## 10. Known gaps / TODOs (hardware-dependent)

- Standalone high-quality photo (`camera.photo`, experimental) is not used, because its `imageData` format is undocumented. Compare it with the in-stream capture we use now.
- Re-add Inputs after doff/don (known issue). The TODO is in `MetaNeuralBandInput`.
- Verify that camera, display and inputs can share one DAT session on Ray-Ban Display.
- Fallback if the phone `SpeechRecognizer` doesn't hear the glasses mic: DAT `mwdat-speech` (experimental; known issue that it stops after about 1 min) or in-stream PCM.
- Production distribution needs a WDC release channel, and experimental capabilities can't ship to production.

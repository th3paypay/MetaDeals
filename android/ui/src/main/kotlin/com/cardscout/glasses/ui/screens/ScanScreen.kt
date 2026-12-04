package com.cardscout.glasses.ui.screens

import android.net.Uri
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.PickVisualMediaRequest
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.FilterChip
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.core.content.FileProvider
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.cardscout.glasses.api.ConditionHint
import com.cardscout.glasses.api.VariantHint
import com.cardscout.glasses.hardware.GlassesDevice
import com.cardscout.glasses.hardware.LinkPhase
import com.cardscout.glasses.ui.AppViewModel
import com.cardscout.glasses.ui.UiState
import com.cardscout.glasses.ui.hud.HudPanel
import java.io.File

@OptIn(ExperimentalLayoutApi::class)
@Composable
fun ScanScreen(vm: AppViewModel, ui: UiState, device: GlassesDevice) {
  val context = LocalContext.current
  val status by device.connection.status.collectAsStateWithLifecycle()
  val connected = status.phase == LinkPhase.CONNECTED
  var pendingPhotoUri by remember { mutableStateOf<Uri?>(null) }

  val takePicture =
      rememberLauncherForActivityResult(ActivityResultContracts.TakePicture()) { ok ->
        val uri = pendingPhotoUri
        if (ok && uri != null) vm.scanFromUri(uri)
      }
  val pickImage =
      rememberLauncherForActivityResult(ActivityResultContracts.PickVisualMedia()) { uri -> if (uri != null) vm.scanFromUri(uri) }

  Column(
      Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(16.dp),
      verticalArrangement = Arrangement.spacedBy(12.dp),
  ) {
    SectionCard("Capture") {
      Button(onClick = { vm.scanFromGlasses() }, enabled = connected && ui.busy == null, modifier = Modifier.fillMaxWidth()) {
        Text(if (connected) "Scan with glasses camera (${device.backend.label})" else "Glasses not connected")
      }
      Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        OutlinedButton(
            onClick = {
              val dir = File(context.cacheDir, "captures").apply { mkdirs() }
              val file = File(dir, "phone_scan.jpg")
              // Authority matches the <provider> in app/src/main/AndroidManifest.xml.
              val uri = FileProvider.getUriForFile(context, context.packageName + ".fileprovider", file)
              pendingPhotoUri = uri
              takePicture.launch(uri)
            },
            enabled = ui.busy == null,
            modifier = Modifier.weight(1f),
        ) {
          Text("Phone camera")
        }
        OutlinedButton(
            onClick = { pickImage.launch(PickVisualMediaRequest(ActivityResultContracts.PickVisualMedia.ImageOnly)) },
            enabled = ui.busy == null,
            modifier = Modifier.weight(1f),
        ) {
          Text("Gallery")
        }
      }
      OutlinedButton(onClick = { vm.voice() }, enabled = ui.busy == null, modifier = Modifier.fillMaxWidth()) {
        Text("Voice command")
      }
      ui.voiceTranscript?.let { Text("Heard: \"$it\"", style = MaterialTheme.typography.bodySmall) }
      Text(
          "On glasses: pinch = scan, double pinch = dismiss, swipe = page, capture button = scan, hold/action = voice.",
          style = MaterialTheme.typography.bodySmall,
          color = MaterialTheme.colorScheme.onSurfaceVariant,
      )
    }

    SectionCard("Deal details (optional)") {
      OutlinedTextField(
          value = ui.askingPrice,
          onValueChange = vm::setAskingPrice,
          label = { Text("Asking price (USD)") },
          keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal),
          singleLine = true,
          modifier = Modifier.fillMaxWidth(),
      )
      OutlinedTextField(
          value = ui.hint,
          onValueChange = vm::setHint,
          label = { Text("Hint, e.g. Charizard 4/102") },
          singleLine = true,
          modifier = Modifier.fillMaxWidth(),
      )
      Text("Condition", style = MaterialTheme.typography.labelLarge)
      FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
        ConditionHint.entries.forEach { c ->
          FilterChip(selected = ui.condition == c, onClick = { vm.setCondition(if (ui.condition == c) null else c) }, label = { Text(c.wireValue) })
        }
      }
      Text("Variant", style = MaterialTheme.typography.labelLarge)
      FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
        VariantHint.entries.forEach { v ->
          FilterChip(selected = ui.variant == v, onClick = { vm.setVariant(if (ui.variant == v) null else v) }, label = { Text(v.label) })
        }
      }
    }

    SectionCard("Glasses HUD preview (600×600)") {
      HudPanel(ui.hud, Modifier.fillMaxWidth().widthIn(max = 420.dp).align(Alignment.CenterHorizontally))
      ui.glassesHudStatus?.let { Text(it, style = MaterialTheme.typography.bodySmall) }
    }

    ui.photo?.let { photo ->
      SectionCard("Last photo (${photo.source.wireValue})") { JpegImage(photo.jpeg, Modifier.fillMaxWidth()) }
    }
  }
}

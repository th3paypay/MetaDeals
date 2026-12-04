package com.cardscout.glasses.ui.screens

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AssistChip
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.input.VisualTransformation
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.cardscout.glasses.ui.AppViewModel
import com.cardscout.glasses.ui.UiState

private val PRESETS = listOf(
    "LAN" to "http://192.168.1.50:8088",
    "Tailscale" to "http://100.64.0.10:8088",
)

@Composable
fun SettingsScreen(vm: AppViewModel, ui: UiState) {
  val settings by vm.settings.collectAsStateWithLifecycle()
  val loaded = settings ?: return
  var baseUrl by remember(loaded.baseUrl) { mutableStateOf(loaded.baseUrl) }
  var token by remember(loaded.deviceToken) { mutableStateOf(loaded.deviceToken) }
  var showToken by remember { mutableStateOf(false) }

  Column(
      Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(16.dp),
      verticalArrangement = Arrangement.spacedBy(12.dp),
  ) {
    SectionCard("Backend") {
      OutlinedTextField(baseUrl, { baseUrl = it }, label = { Text("Base URL") }, singleLine = true, modifier = Modifier.fillMaxWidth())
      Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        PRESETS.forEach { (label, url) -> AssistChip(onClick = { baseUrl = url }, label = { Text(label) }) }
      }
      OutlinedTextField(
          token,
          { token = it },
          label = { Text("Device token (from admin dashboard)") },
          singleLine = true,
          visualTransformation = if (showToken) VisualTransformation.None else PasswordVisualTransformation(),
          modifier = Modifier.fillMaxWidth(),
      )
      Row(verticalAlignment = Alignment.CenterVertically) {
        Text("Show token", Modifier.weight(1f))
        Switch(showToken, { showToken = it })
      }
      Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        Button(onClick = { vm.saveBackend(baseUrl, token) }) { Text("Save") }
        OutlinedButton(onClick = { vm.checkBackend() }) { Text("Test connection") }
      }
      ui.backendStatus?.let { Text(it, style = MaterialTheme.typography.bodySmall) }
      Text("Plain HTTP is allowed (LAN / Tailscale). Save before testing.", style = MaterialTheme.typography.bodySmall)
    }

    SectionCard("Backend session") {
      KeyValue("Session id", loaded.sessionId ?: "(created on first scan)")
      KeyValue("Label", loaded.sessionLabel)
      OutlinedButton(onClick = { vm.newBackendSession() }) { Text("Start new session") }
    }

    SectionCard("Voice") {
      Row(verticalAlignment = Alignment.CenterVertically) {
        Column(Modifier.weight(1f)) {
          Text("Use phone speech recognizer with simulated glasses")
          Text("Off = scripted phrases (no mic needed).", style = MaterialTheme.typography.bodySmall)
        }
        Switch(loaded.usePhoneSpeechWithSimulator, { vm.setPhoneSpeechWithSimulator(it) })
      }
    }
  }
}

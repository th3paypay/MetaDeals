package com.cardscout.glasses.ui.screens

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AssistChip
import androidx.compose.material3.Button
import androidx.compose.material3.FilterChip
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.cardscout.glasses.hardware.Capability
import com.cardscout.glasses.hardware.GlassesDevice
import com.cardscout.glasses.hardware.GlassesPermission
import com.cardscout.glasses.hardware.HardwareBackend
import com.cardscout.glasses.hardware.LinkPhase
import com.cardscout.glasses.hardware.PermissionState
import com.cardscout.glasses.hardware.mock.MockGlassesWorld
import com.cardscout.glasses.ui.AppViewModel
import com.cardscout.glasses.ui.UiState

@OptIn(ExperimentalLayoutApi::class)
@Composable
fun ConnectScreen(vm: AppViewModel, ui: UiState, device: GlassesDevice) {
  val settings by vm.settings.collectAsStateWithLifecycle()
  val status by device.connection.status.collectAsStateWithLifecycle()
  val snapshot by device.status.snapshot.collectAsStateWithLifecycle()
  val inputPhase by device.input.phase.collectAsStateWithLifecycle()

  Column(
      Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(16.dp),
      verticalArrangement = Arrangement.spacedBy(12.dp),
  ) {
    SectionCard("Hardware backend") {
      Row(verticalAlignment = Alignment.CenterVertically) {
        Column(Modifier.weight(1f)) {
          Text("Use real glasses (Meta DAT SDK)")
          Text(
              if (vm.metaAvailable) "Off = simulated glasses. Real hardware paths are UNTESTED until the glasses arrive."
              else "This is the '${vm.flavorName}' build without the Meta SDK. Build the 'meta' flavor for real glasses.",
              style = MaterialTheme.typography.bodySmall,
          )
        }
        Switch(
            checked = settings?.useRealGlasses == true && vm.metaAvailable,
            onCheckedChange = { vm.setUseRealGlasses(it) },
            enabled = vm.metaAvailable,
        )
      }
    }

    SectionCard("Connection") {
      KeyValue("State", status.phase.name)
      KeyValue("Detail", status.detail)
      KeyValue("Input", inputPhase.name)
      Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        Button(onClick = { vm.connect() }, enabled = ui.busy == null && status.phase != LinkPhase.CONNECTED) { Text("Connect") }
        OutlinedButton(onClick = { vm.disconnect() }) { Text("Disconnect") }
      }
      vm.extraActions().forEach { action ->
        TextButton(onClick = { action.run() }) { Text(action.label) }
      }
    }

    SectionCard("Device status") {
      val s = snapshot
      if (s == null) {
        Text("No glasses known to the SDK yet.", style = MaterialTheme.typography.bodySmall)
      } else {
        KeyValue("Name", s.name)
        KeyValue("Model", s.model)
        KeyValue("Linked", s.linked.toString())
        KeyValue("Battery", s.batteryPercent?.let { "$it%" + if (s.charging == true) " (charging)" else "" })
        KeyValue("Worn", s.worn?.toString())
        KeyValue("Hinge open", s.hingeOpen?.toString())
        KeyValue("Thermal", s.thermal)
        KeyValue("Display capable", s.displayCapable.toString())
        KeyValue("Firmware", s.firmware)
        KeyValue("Compatibility", s.compatibility)
      }
    }

    SectionCard("Glasses permissions") {
      GlassesPermission.entries.forEach { p ->
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
          Text(p.name, Modifier.weight(1f))
          OutlinedButton(onClick = { vm.checkPermission(p) }) { Text("Check") }
          Button(onClick = { vm.requestPermission(p) }) { Text("Request") }
        }
      }
    }

    SectionCard("Capability checks") {
      FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        AssistChip(onClick = { vm.testCapture() }, label = { Text("Photo") })
        AssistChip(onClick = { vm.testStream() }, label = { Text("Stream 5s") })
        AssistChip(onClick = { vm.testMic() }, label = { Text("Mic level") })
        AssistChip(onClick = { vm.testDisplay() }, label = { Text("Display") })
        AssistChip(onClick = { vm.startInput() }, label = { Text("Start input") })
      }
      if (ui.testLog.isEmpty()) Text("Results appear here.", style = MaterialTheme.typography.bodySmall)
      ui.testLog.forEach { Text(it, style = MaterialTheme.typography.bodySmall) }
      if (ui.inputLog.isNotEmpty()) {
        Text("Recent input events", style = MaterialTheme.typography.labelLarge)
        ui.inputLog.forEach { Text(it, style = MaterialTheme.typography.bodySmall) }
      }
    }

    SectionCard("Capability support (${device.backend.label})") {
      device.supportMatrix().forEach { (cap, support) ->
        Column(Modifier.fillMaxWidth()) {
          Text("${cap.label}: ${support.name}", style = MaterialTheme.typography.bodyMedium)
          Text(support.description, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
      }
    }

    device.simulator?.let { world ->
      if (device.backend == HardwareBackend.MOCK) SimulatorPanel(vm, world)
    }
  }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun SimulatorPanel(vm: AppViewModel, world: MockGlassesWorld) {
  val faults by world.activeFaults.collectAsStateWithLifecycle()
  var persistent by remember { mutableStateOf(false) }
  var denyPermissions by remember { mutableStateOf(world.permissionRequestOutcome == PermissionState.DENIED) }

  SectionCard("Simulator controls") {
    Text("Neural Band / buttons", style = MaterialTheme.typography.labelLarge)
    FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
      AssistChip(onClick = { vm.simulateInput("pinch") }, label = { Text("Pinch") })
      AssistChip(onClick = { vm.simulateInput("double_pinch") }, label = { Text("Double pinch") })
      AssistChip(onClick = { vm.simulateInput("left") }, label = { Text("Swipe ◀") })
      AssistChip(onClick = { vm.simulateInput("right") }, label = { Text("Swipe ▶") })
      AssistChip(onClick = { vm.simulateInput("capture") }, label = { Text("Capture btn") })
      AssistChip(onClick = { vm.simulateInput("capture_hold") }, label = { Text("Capture hold") })
      AssistChip(onClick = { vm.simulateInput("action") }, label = { Text("Action btn") })
    }
    Text("Device", style = MaterialTheme.typography.labelLarge)
    FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
      AssistChip(onClick = { world.simulateDisconnect() }, label = { Text("Drop link") })
      AssistChip(onClick = { world.setBattery(8) }, label = { Text("Battery 8%") })
      AssistChip(onClick = { world.setWorn(false) }, label = { Text("Take off") })
      AssistChip(onClick = { world.setWorn(true) }, label = { Text("Put on") })
    }
    Row(verticalAlignment = Alignment.CenterVertically) {
      Text("Permission requests return DENIED", Modifier.weight(1f))
      Switch(
          checked = denyPermissions,
          onCheckedChange = {
            denyPermissions = it
            world.permissionRequestOutcome = if (it) PermissionState.DENIED else PermissionState.GRANTED
          },
      )
    }
    Text("Fault injection", style = MaterialTheme.typography.labelLarge)
    Row(verticalAlignment = Alignment.CenterVertically) {
      Text("Persistent (until cleared)", Modifier.weight(1f))
      Switch(checked = persistent, onCheckedChange = { persistent = it })
    }
    FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
      Capability.entries.forEach { cap ->
        FilterChip(
            selected = faults.containsKey(cap),
            onClick = {
              if (faults.containsKey(cap)) world.clearFault(cap)
              else world.injectFault(cap, "Injected ${cap.label} failure", if (persistent) -1 else 1)
            },
            label = { Text(cap.label) },
        )
      }
    }
    faults.forEach { (cap, msg) -> Text("• ${cap.label}: $msg", style = MaterialTheme.typography.bodySmall) }
    if (faults.isNotEmpty()) TextButton(onClick = { world.clearFaults() }) { Text("Clear all faults") }
  }
}

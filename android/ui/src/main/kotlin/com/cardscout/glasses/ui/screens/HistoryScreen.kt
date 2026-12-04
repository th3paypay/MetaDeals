package com.cardscout.glasses.ui.screens

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.Card
import androidx.compose.material3.FilterChip
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.cardscout.glasses.model.ScanResult
import com.cardscout.glasses.ui.AppViewModel
import com.cardscout.glasses.ui.UiState
import com.cardscout.glasses.ui.hud.HudColors

@Composable
fun HistoryScreen(vm: AppViewModel, ui: UiState) {
  LaunchedEffect(Unit) { vm.refreshHistory() }
  Column(Modifier.fillMaxSize().padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
      FilterChip(selected = ui.historyThisSessionOnly, onClick = { vm.setHistoryThisSessionOnly(true) }, label = { Text("This session") })
      FilterChip(selected = !ui.historyThisSessionOnly, onClick = { vm.setHistoryThisSessionOnly(false) }, label = { Text("All") })
      OutlinedButton(onClick = { vm.refreshHistory() }) { Text(if (ui.historyLoading) "Loading…" else "Refresh") }
    }
    ui.historyError?.let { Text(it, color = MaterialTheme.colorScheme.error) }
    if (!ui.historyLoading && ui.history.isEmpty() && ui.historyError == null) Text("No scans yet.")
    LazyColumn(verticalArrangement = Arrangement.spacedBy(8.dp)) {
      items(ui.history, key = { it.id.ifBlank { it.hashCode().toString() } }) { scan -> HistoryRow(scan) { vm.openScan(scan.id) } }
    }
  }
}

@Composable
private fun HistoryRow(scan: ScanResult, onClick: () -> Unit) {
  val title = scan.card?.name?.let { name -> listOfNotNull(name, scan.card?.number).joinToString(" ") } ?: scan.display?.headline ?: "Scan ${scan.id}"
  val verdict = scan.recommendation?.verdict
  Card(Modifier.fillMaxWidth().clickable(enabled = scan.id.isNotBlank(), onClick = onClick)) {
    Row(Modifier.padding(12.dp), verticalAlignment = Alignment.CenterVertically) {
      Column(Modifier.weight(1f)) {
        Text(title, fontWeight = FontWeight.SemiBold)
        Text(listOfNotNull(scan.card?.setName, scan.createdAt, scan.status).joinToString(" · "), style = MaterialTheme.typography.bodySmall)
      }
      verdict?.let {
        val color = scan.display?.accentValue?.let(HudColors::accent) ?: MaterialTheme.colorScheme.secondary
        Text(it, color = color, fontWeight = FontWeight.Bold)
      }
    }
  }
}

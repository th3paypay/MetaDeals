package com.cardscout.glasses.ui

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.List
import androidx.compose.material.icons.filled.Home
import androidx.compose.material.icons.filled.Info
import androidx.compose.material.icons.filled.Search
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewmodel.compose.viewModel
import com.cardscout.glasses.ui.screens.ConnectScreen
import com.cardscout.glasses.ui.screens.HistoryScreen
import com.cardscout.glasses.ui.screens.ResultScreen
import com.cardscout.glasses.ui.screens.ScanScreen
import com.cardscout.glasses.ui.screens.SettingsScreen

private val bottomTabs: List<Pair<Tab, ImageVector>> =
    listOf(
        Tab.CONNECT to Icons.Filled.Home,
        Tab.SCAN to Icons.Filled.Search,
        Tab.RESULT to Icons.Filled.Info,
        Tab.HISTORY to Icons.AutoMirrored.Filled.List,
    )

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun CardScoutRoot(vm: AppViewModel = viewModel()) {
  val ui by vm.ui.collectAsStateWithLifecycle()
  val device by vm.glasses.collectAsStateWithLifecycle()
  val snackbar = remember { SnackbarHostState() }

  LaunchedEffect(ui.message) {
    ui.message?.let {
      snackbar.showSnackbar(it)
      vm.consumeMessage()
    }
  }

  Scaffold(
      topBar = {
        TopAppBar(
            title = {
              Column {
                Text("Card Scout")
                Text(
                    "${device.backend.label} · ${vm.flavorName} build",
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.secondary,
                )
              }
            },
            actions = {
              IconButton(onClick = { vm.select(Tab.SETTINGS) }) { Icon(Icons.Filled.Settings, contentDescription = "Settings") }
            },
        )
      },
      bottomBar = {
        NavigationBar {
          bottomTabs.forEach { (tab, icon) ->
            NavigationBarItem(
                selected = ui.tab == tab,
                onClick = { vm.select(tab) },
                icon = { Icon(icon, contentDescription = tab.title) },
                label = { Text(tab.title) },
            )
          }
        }
      },
      snackbarHost = { SnackbarHost(snackbar) },
  ) { padding ->
    Column(Modifier.fillMaxSize().padding(padding)) {
      ui.busy?.let {
        LinearProgressIndicator(Modifier.fillMaxWidth())
        Text(it, style = MaterialTheme.typography.labelMedium, modifier = Modifier.padding(horizontal = 16.dp, vertical = 4.dp))
      }
      when (ui.tab) {
        Tab.CONNECT -> ConnectScreen(vm, ui, device)
        Tab.SCAN -> ScanScreen(vm, ui, device)
        Tab.RESULT -> ResultScreen(vm, ui)
        Tab.HISTORY -> HistoryScreen(vm, ui)
        Tab.SETTINGS -> SettingsScreen(vm, ui)
      }
    }
  }
}


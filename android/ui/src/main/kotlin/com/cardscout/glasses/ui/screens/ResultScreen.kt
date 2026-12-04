package com.cardscout.glasses.ui.screens

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.cardscout.glasses.ui.AppViewModel
import com.cardscout.glasses.ui.Tab
import com.cardscout.glasses.ui.UiState
import com.cardscout.glasses.ui.hud.HudPanel

@Composable
fun ResultScreen(vm: AppViewModel, ui: UiState) {
  val scan = ui.scan
  Column(
      Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(16.dp),
      verticalArrangement = Arrangement.spacedBy(12.dp),
  ) {
    SectionCard("Glasses HUD") {
      HudPanel(ui.hud, Modifier.fillMaxWidth().widthIn(max = 420.dp).align(Alignment.CenterHorizontally))
      val pages = scan?.hudPages.orEmpty()
      if (pages.size > 1) {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
          OutlinedButton(onClick = { vm.page(-1) }, enabled = ui.pageIndex > 0) { Text("◀ Prev") }
          Text("Page ${ui.pageIndex + 1} / ${pages.size}")
          OutlinedButton(onClick = { vm.page(+1) }, enabled = ui.pageIndex < pages.lastIndex) { Text("Next ▶") }
        }
      }
      ui.glassesHudStatus?.let { Text(it, style = MaterialTheme.typography.bodySmall) }
      TextButton(onClick = { vm.dismiss() }) { Text("Dismiss HUD") }
    }

    if (scan == null) {
      Text("No scan yet. Go to Scan to capture a card.")
      TextButton(onClick = { vm.select(Tab.SCAN) }) { Text("Go to Scan") }
      return@Column
    }

    scan.recommendation?.let { rec ->
      SectionCard("Recommendation") {
        Text(rec.verdict ?: "—", style = MaterialTheme.typography.headlineSmall, fontWeight = FontWeight.Bold)
        rec.summary?.let { Text(it) }
      }
    }

    SectionCard("Card") {
      val card = scan.card
      if (card == null) Text("Card not identified.")
      KeyValue("Name", card?.name)
      KeyValue("Set", card?.setName)
      KeyValue("Number", card?.number)
      KeyValue("Rarity", card?.rarity)
      KeyValue("Variant", card?.variant)
      KeyValue("Catalog id", card?.catalogId)
      KeyValue("Status", scan.status)
      KeyValue("Scan id", scan.id)
      KeyValue("Created", scan.createdAt)
      scan.identification?.let { id ->
        KeyValue("Confidence", percent(id.confidence))
        KeyValue("Method", id.method)
        val alts = id.alternativeLabels()
        if (alts.isNotEmpty()) Text("Alternatives: " + alts.joinToString("; "), style = MaterialTheme.typography.bodySmall)
      }
    }

    scan.offer?.let { offer ->
      SectionCard("Offer") {
        KeyValue("Opening", money(offer.opening, offer.currency))
        KeyValue("Target", money(offer.target, offer.currency))
        KeyValue("Maximum", money(offer.maximum, offer.currency))
        offer.basis?.let { Text(it, style = MaterialTheme.typography.bodySmall) }
      }
    }

    scan.market?.let { market ->
      SectionCard("Market prices") {
        KeyValue("Reference", money(market.referencePriceUsd))
        market.sources.forEach { s ->
          KeyValue(
              listOfNotNull(s.source, s.priceType).joinToString(" · ") + if (s.isFixture) " (FIXTURE)" else "",
              money(s.price, s.currency),
          )
        }
        if (market.sources.any { it.isFixture }) {
          Text("Fixture prices are sample data, not live market quotes.", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.error)
        }
      }
    }

    scan.comps?.let { comps ->
      SectionCard("Sold comps") {
        if (!comps.available) Text("Unavailable: ${comps.reason ?: "unknown reason"}", style = MaterialTheme.typography.bodySmall)
        comps.items.forEach { c -> KeyValue(listOfNotNull(c.title, c.soldAt).joinToString(" · "), money(c.price, c.currency)) }
      }
    }

    scan.condition?.let { cond ->
      SectionCard("Condition") {
        KeyValue("Grade estimate", cond.gradeEstimate)
        KeyValue("Confidence", percent(cond.confidence))
        cond.issues.forEach { Text("• $it", style = MaterialTheme.typography.bodySmall) }
        cond.notes?.let { Text(it, style = MaterialTheme.typography.bodySmall) }
      }
    }

    if (scan.errors.isNotEmpty()) {
      SectionCard("Errors") { scan.errors.forEach { Text("• $it", color = MaterialTheme.colorScheme.error) } }
    }

    ui.photo?.let { photo -> SectionCard("Photo") { JpegImage(photo.jpeg, Modifier.fillMaxWidth()) } }
  }
}

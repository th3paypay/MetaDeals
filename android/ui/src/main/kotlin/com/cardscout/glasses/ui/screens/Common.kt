package com.cardscout.glasses.ui.screens

import android.graphics.BitmapFactory
import androidx.compose.foundation.Image
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.Card
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp

@Composable
fun SectionCard(title: String, modifier: Modifier = Modifier, content: @Composable ColumnScope.() -> Unit) {
  Card(modifier.fillMaxWidth()) {
    Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
      Text(title, style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold)
      content()
    }
  }
}

@Composable
fun KeyValue(key: String, value: String?) {
  if (value.isNullOrBlank()) return
  Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
    Text(key, style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
    Text(value, style = MaterialTheme.typography.bodyMedium, modifier = Modifier.padding(start = 12.dp))
  }
}

@Composable
fun JpegImage(bytes: ByteArray, modifier: Modifier = Modifier) {
  val bitmap = remember(bytes) { BitmapFactory.decodeByteArray(bytes, 0, bytes.size)?.asImageBitmap() }
  if (bitmap != null) {
    Image(bitmap, contentDescription = "Scanned photo", modifier = modifier.heightIn(max = 260.dp), contentScale = ContentScale.Fit)
  } else {
    Text("(image could not be decoded)", style = MaterialTheme.typography.bodySmall)
  }
}

fun money(value: Double?, currency: String? = "USD"): String? =
    value?.let { if (currency == null || currency == "USD") "$" + "%,.2f".format(it) else "%,.2f %s".format(it, currency) }

fun percent(value: Double?): String? = value?.let { "${(it * 100).toInt()}%" }

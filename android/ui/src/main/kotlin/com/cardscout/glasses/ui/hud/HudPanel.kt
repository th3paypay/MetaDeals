package com.cardscout.glasses.ui.hud

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.TextUnit
import androidx.compose.ui.unit.dp
import com.cardscout.glasses.hud.HudFormatter
import com.cardscout.glasses.model.Accent
import com.cardscout.glasses.model.HudDisplay
import com.cardscout.glasses.model.HudLayout

object HudColors {
  val Background = Color(0xFF000000)
  val Primary = Color(0xFFFFFFFF)
  val Secondary = Color(0xFFB0B8C0)
  fun accent(a: Accent): Color =
      when (a) {
        Accent.GREEN -> Color(0xFF3DDC84)
        Accent.AMBER -> Color(0xFFFFB300)
        Accent.RED -> Color(0xFFFF5252)
        Accent.BLUE -> Color(0xFF40C4FF)
        Accent.VIOLET -> Color(0xFFA993FF)
        Accent.TEAL -> Color(0xFF2DD4BF)
      }
}

/**
 * Phone-side preview of the 600x600 monocular HUD. Everything is laid out in "glasses pixels"
 * (0..600) and scaled to the available width, so proportions match the real display.
 *
 * Note: the real DAT display only supports two text colours and a fixed icon set; this preview
 * shows the accent as colour, while the glasses renderer conveys it with an icon.
 */
@Composable
fun HudPanel(display: HudDisplay, modifier: Modifier = Modifier) {
  val hud = HudFormatter.normalize(display)
  val accent = HudColors.accent(if (hud.layoutValue == HudLayout.ERROR) Accent.RED else hud.accentValue)
  BoxWithConstraints(modifier.aspectRatio(1f).background(HudColors.Background, RoundedCornerShape(12.dp))) {
    val density = LocalDensity.current
    val unitPx = constraints.maxWidth / 600f
    fun gp(v: Int): Dp = with(density) { (v * unitPx).toDp() }
    fun gs(v: Int): TextUnit = with(density) { (v * unitPx).toSp() }

    val life = HudFormatter.isLife(hud)
    Column(Modifier.fillMaxSize().padding(gp(36)), verticalArrangement = Arrangement.spacedBy(gp(10))) {
      hud.kicker?.let {
        Text(it.uppercase(), color = accent, fontSize = gs(24), fontWeight = FontWeight.Bold, letterSpacing = gs(2), maxLines = 1)
      }
      if (life) {
        if (hud.headline.isNotBlank()) {
          Text(hud.headline, color = HudColors.Primary, fontSize = gs(40), fontWeight = FontWeight.Bold, maxLines = 2, overflow = TextOverflow.Ellipsis)
        }
      } else Row(verticalAlignment = Alignment.CenterVertically) {
        Box(Modifier.width(gp(10)).height(gp(52)).background(accent, RoundedCornerShape(gp(4))))
        Spacer(Modifier.width(gp(16)))
        Text(hud.headline, color = HudColors.Primary, fontSize = gs(46), fontWeight = FontWeight.Bold, maxLines = 1, overflow = TextOverflow.Ellipsis)
      }
      hud.subhead?.let { Text(it, color = HudColors.Secondary, fontSize = gs(28), maxLines = 1, overflow = TextOverflow.Ellipsis) }
      hud.verdict?.let { verdict ->
        Box(
            Modifier.background(accent, RoundedCornerShape(gp(10))).padding(horizontal = gp(18), vertical = gp(6)),
        ) {
          Text(verdict, color = Color.Black, fontSize = gs(36), fontWeight = FontWeight.ExtraBold)
        }
      }
      hud.lines.forEach { line ->
        if (life) {
          // whole bullets at 30 px: ~0.7 deg at the display's 42 px/deg (Glimmer: most text 0.7-0.9 deg)
          Text(if (hud.layoutValue == HudLayout.STEP || hud.layoutValue == HudLayout.CAPTIONS) line else "• $line", color = HudColors.Primary, fontSize = gs(30),
              fontWeight = FontWeight.Medium, maxLines = 3, overflow = TextOverflow.Ellipsis)
        } else {
          Text(line, color = HudColors.Primary, fontSize = gs(30), maxLines = 1, overflow = TextOverflow.Ellipsis, fontFamily = FontFamily.SansSerif)
        }
      }
      Spacer(Modifier.weight(1f))
      hud.footer?.let {
        Text(it, color = HudColors.Secondary, fontSize = gs(24), maxLines = 1, modifier = Modifier.fillMaxWidth())
      }
    }
    Box(Modifier.fillMaxSize().border(gp(3), accent.copy(alpha = 0.6f), RoundedCornerShape(12.dp)))
  }
}

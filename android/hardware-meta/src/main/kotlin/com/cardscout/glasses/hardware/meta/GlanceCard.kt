package com.cardscout.glasses.hardware.meta

import android.graphics.Bitmap
import android.graphics.BlurMaskFilter
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.Path
import android.graphics.RectF
import android.graphics.Typeface
import android.text.Layout
import android.text.StaticLayout
import android.text.TextPaint
import android.text.TextUtils
import com.cardscout.glasses.model.Accent
import com.cardscout.glasses.model.HudDisplay
import com.cardscout.glasses.model.HudLayout

/**
 * The glasses card drawn as one picture, as large as the 600x600 display allows.
 *
 * DAT's text comes in three fixed sizes (HEADING/BODY/META) and its icons in one, which reads small in the bottom-right
 * corner of view. `image(bitmap = …, sizePreset = ImageSize.FILL)` has no such limit, so the card is drawn here and
 * sent as an image, with the real DAT buttons underneath.
 *
 * Design rules (tested on the Ray-Ban Display, whose additive optics blur small, thin or dim text):
 * - two text tiers only: BIG (46-60 px, medium weight, near-white) and HERO (64-170 px); nothing smaller but the
 *   label (36 px bold capitals in the accent colour) and page dots
 * - no dim grey text: anything not worth full brightness is not on the card (it is spoken, or on the phone)
 * - one hero per card: the price on a deal, the word on a title card, the answer otherwise
 * - black is see-through, so the card is mostly black; one accent colour; line symbols glow softly
 */
object GlanceCard {
  const val W = 600
  const val H = 420  // the rest of the 600 px is the button row

  private const val PAD = 24f
  private val WHITE = Color.rgb(255, 255, 255)
  private val NEAR = Color.argb(238, 255, 255, 255)  // supporting text: as bright as the headline, lighter weight
  private val FAINT = Color.argb(110, 255, 255, 255)  // page dots only
  private val LIGHT = Typeface.create("sans-serif-light", Typeface.NORMAL)
  private val REGULAR = Typeface.create("sans-serif", Typeface.NORMAL)
  private val MEDIUM = Typeface.create("sans-serif-medium", Typeface.NORMAL)
  private val BOLD = Typeface.create("sans-serif", Typeface.BOLD)
  private val CONTENT_W = (W - 2 * PAD).toInt()

  fun accentColor(a: Accent): Int = when (a) {
    Accent.GREEN -> Color.rgb(110, 231, 160)
    Accent.AMBER -> Color.rgb(252, 200, 90)
    Accent.RED -> Color.rgb(255, 128, 128)
    Accent.BLUE -> Color.rgb(125, 185, 255)
    Accent.VIOLET -> Color.rgb(185, 160, 255)
    Accent.TEAL -> Color.rgb(94, 230, 210)
  }

  private fun glyphFor(hud: HudDisplay): String =
      if (hud.layoutValue == HudLayout.ERROR) "warning"
      else hud.icon ?: when (hud.accentValue) {
        Accent.AMBER, Accent.RED -> "warning"
        else -> "spark"
      }

  /** The accent colour the card is drawn in (the PNG palette is built from it). */
  fun accentOf(hud: HudDisplay): Int = if (hud.layoutValue == HudLayout.ERROR) accentColor(Accent.AMBER) else accentColor(hud.accentValue)

  const val TILE_W = 288
  const val TILE_H = 104

  /**
   * A big button, drawn: DAT's own buttons come in one small size the wearer found hard to read. The default (pinch)
   * action is filled in the accent colour with the label cut out of it; the others are outlined.
   */
  fun renderButtonPng(label: String, primary: Boolean, accent: Int): ByteArray {
    val bmp = Bitmap.createBitmap(TILE_W, TILE_H, Bitmap.Config.ARGB_8888)
    val c = Canvas(bmp)
    c.drawColor(Color.BLACK)
    val r = RectF(4f, 4f, TILE_W - 4f, TILE_H - 4f)
    val box = Paint(Paint.ANTI_ALIAS_FLAG).apply {
      color = accent
      style = if (primary) Paint.Style.FILL else Paint.Style.STROKE
      strokeWidth = 4f
    }
    c.drawRoundRect(r, TILE_H / 2f, TILE_H / 2f, box)
    val text = TextPaint(Paint.ANTI_ALIAS_FLAG).apply {
      color = if (primary) Color.BLACK else WHITE
      textSize = 46f
      typeface = if (primary) BOLD else MEDIUM
      textAlign = Paint.Align.CENTER
    }
    val fitted = TextUtils.ellipsize(label, text, TILE_W - 40f, TextUtils.TruncateAt.END).toString()
    c.drawText(fitted, TILE_W / 2f, TILE_H / 2f - (text.descent() + text.ascent()) / 2f, text)
    return PalettePng.encode(bmp, accent)
  }

  /** The card as a small lossless PNG (see [PalettePng]). */
  fun renderPng(hud: HudDisplay): ByteArray = PalettePng.encode(render(hud), accentOf(hud))

  fun render(hud: HudDisplay): Bitmap {
    val bmp = Bitmap.createBitmap(W, H, Bitmap.Config.ARGB_8888)
    val c = Canvas(bmp)
    c.drawColor(Color.BLACK)
    val accent = accentOf(hud)
    val legacyHero = legacyVerdict(hud)  // older backends: "BUY · $42" in the verdict field
    when {
      hud.layoutValue == HudLayout.CAPTIONS -> captions(c, hud, accent)
      hud.layoutValue == HudLayout.PROGRESS -> title(c, hud.copy(headline = hud.headline.trimEnd('…', '.') + "…"), accent)
      hud.layoutValue == HudLayout.TITLE -> title(c, hud, accent)
      hud.layoutValue == HudLayout.LIST -> list(c, hud, accent)
      !hud.hero.isNullOrBlank() -> deal(c, hud, accent)
      legacyHero != null -> deal(c, hud.copy(kicker = legacyHero.first, hero = legacyHero.second), accent)
      hud.headline.equals("Fun fact", ignoreCase = true) && hud.lines.isNotEmpty() ->
          // the fact is the content: it becomes the big text, under a FUN FACT label, with its subject below
          answer(c, hud.copy(kicker = "FUN FACT", headline = hud.lines.first(), lines = listOfNotNull(hud.subhead), subhead = null),
              accent, headMin = 46f, headLines = 4)
      else -> answer(c, hud, accent)
    }
    dots(c, hud, accent)
    return bmp
  }

  private fun legacyVerdict(hud: HudDisplay): Pair<String, String>? {
    val m = Regex("^([A-Za-z ]+?)\\s*[·•:\\-–—]\\s*(.+)$").find(hud.verdict?.trim() ?: return null) ?: return null
    return m.groupValues[1].uppercase() to m.groupValues[2]
  }

  // ------------------------------------------------------------------------------------------------ layouts

  /** A large glowing symbol in a ring, the word very big, at most two short hint lines. */
  private fun title(c: Canvas, hud: HudDisplay, accent: Int) {
    val cx = W / 2f
    val r = 62f
    val cy = 8f + r
    ring(c, cx, cy, r, accent)
    glyph(c, glyphFor(hud), cx, cy, r * 0.6f, accent, stroke = 6.5f)
    var y = cy + r + 10f
    val head = fit(hud.headline, CONTENT_W, REGULAR, WHITE, 104f, 64f, maxLines = 1, maxH = 130f, center = true)
    draw(c, head.layout, PAD, y)
    y += head.height + 4f
    val hint = hud.lines.take(2).joinToString("\n").ifBlank { null } ?: return
    val h = fit(hint, CONTENT_W, MEDIUM, NEAR, 50f, 40f, maxLines = 2, maxH = H - y - 22f, center = true)
    draw(c, h.layout, PAD, y)
  }

  /** Answers: label row, the answer big, then supporting lines only as long as they stay big. */
  private fun answer(c: Canvas, hud: HudDisplay, accent: Int, headMin: Float = 56f, headLines: Int = 3) {
    val label = hud.kicker?.substringBefore("·")?.trim()?.ifBlank { null }
        ?: if (hud.layoutValue == HudLayout.ERROR) "PROBLEM" else "SCOUT"
    var y = labelRow(c, glyphFor(hud), label, accent)
    val head = fit(hud.headline, CONTENT_W, MEDIUM, WHITE, 84f, headMin, maxLines = headLines, maxH = 230f)
    draw(c, head.layout, PAD, y)
    y += head.height + 10f
    body(c, listOfNotNull(hud.subhead) + hud.lines, y)
  }

  /** A priced card, find or listing: verdict as the label, the price as the hero, then the name and one fragment. */
  private fun deal(c: Canvas, hud: HudDisplay, accent: Int) {
    var y = labelRow(c, glyphFor(hud), (hud.kicker ?: "").substringBefore("·").trim().uppercase(), accent)
    val hero = fit(hud.hero!!, CONTENT_W, if (hud.hero!!.length <= 6) LIGHT else REGULAR, WHITE, 170f, 96f, maxLines = 1, maxH = 190f)
    draw(c, hero.layout, PAD - 6f, y - 26f)  // optical alignment: big thin digits sit inside their box
    y += hero.height - 26f
    val name = fit(hud.headline, CONTENT_W, MEDIUM, WHITE, 60f, 46f, maxLines = 2, maxH = 130f)
    draw(c, name.layout, PAD, y)
    y += name.height + 6f
    body(c, hud.lines, y, maxLines = 1)
  }

  /** Several finds (a shelf, a binder page): up to three rows, name left and value right in the accent colour. */
  private fun list(c: Canvas, hud: HudDisplay, accent: Int) {
    val label = listOfNotNull(hud.kicker, hud.hero).joinToString(" · ")
    var y = labelRow(c, glyphFor(hud), label, accent) + 4f
    val name = TextPaint(Paint.ANTI_ALIAS_FLAG).apply { color = WHITE; textSize = 52f; typeface = MEDIUM }
    val value = TextPaint(Paint.ANTI_ALIAS_FLAG).apply { color = accent; textSize = 52f; typeface = BOLD }
    for (row in hud.lines.take(3)) {
      val (left, right) = row.split('\t', limit = 2).let { it[0] to it.getOrElse(1) { "" } }
      val vw = value.measureText(right)
      val room = CONTENT_W - vw - 20f
      c.drawText(TextUtils.ellipsize(left, name, room, TextUtils.TruncateAt.END).toString(), PAD, y + 50f, name)
      c.drawText(right, W - PAD - vw, y + 50f, value)
      y += 84f
      if (y > H - 60f) break
    }
  }

  /** Captions: only the newest words, big and bright, sitting low; the label on top. */
  private fun captions(c: Canvas, hud: HudDisplay, accent: Int) {
    val text = hud.lines.lastOrNull { it.isNotBlank() } ?: hud.headline
    val last = fit(text, CONTENT_W, MEDIUM, WHITE, 68f, 48f, maxLines = 4, maxH = H - 110f)
    draw(c, last.layout, PAD, H - PAD - last.height)
    labelRow(c, "captions", (hud.kicker ?: "CAPTIONS").substringBefore("·").trim().uppercase(), accent)
  }

  // ------------------------------------------------------------------------------------------------ pieces

  /** Symbol + capitals in the accent colour; returns the y where content below starts. */
  private fun labelRow(c: Canvas, glyph: String, label: String, accent: Int): Float {
    val size = 44f
    val top = PAD - 8f
    glyph(c, glyph, PAD + size / 2, top + size / 2, size / 2, accent, stroke = 5f)
    val p = TextPaint(Paint.ANTI_ALIAS_FLAG).apply {
      color = accent
      textSize = 36f
      typeface = BOLD
      letterSpacing = 0.08f
    }
    c.drawText(TextUtils.ellipsize(label, p, W - 2 * PAD - size - 16f, TextUtils.TruncateAt.END).toString(),
        PAD + size + 14f, top + size / 2 + 13f, p)
    return top + size + 16f
  }

  /** Supporting lines at 46-52 px: two if both fit, else the first, else none. Never shrunk below readable. */
  private fun body(c: Canvas, lines: List<String>, top: Float, maxLines: Int = 2) {
    val items = lines.filter { it.isNotBlank() }.take(maxLines)
    val room = H - top - 34f  // clear of the page dots
    if (items.isEmpty() || room < 50f) return
    val both = fit(items.joinToString("\n"), CONTENT_W, MEDIUM, NEAR, 52f, 46f, maxLines = items.size, maxH = room, ellipsize = false)
    if (both.fits) { draw(c, both.layout, PAD, top); return }
    val one = fit(items[0], CONTENT_W, MEDIUM, NEAR, 52f, 46f, maxLines = 2, maxH = room)
    if (one.layout.height <= room) draw(c, one.layout, PAD, top)
  }

  /** Page dots, centred at the bottom: the current one in the accent colour. */
  private fun dots(c: Canvas, hud: HudDisplay, accent: Int) {
    val m = Regex("^(\\d+)/(\\d+)").find(hud.footer.orEmpty()) ?: return
    val n = m.groupValues[2].toInt().coerceIn(1, 8)
    if (n < 2) return
    val cur = m.groupValues[1].toInt()
    val p = Paint(Paint.ANTI_ALIAS_FLAG)
    val gap = 28f
    val x0 = W / 2f - (n - 1) * gap / 2
    for (i in 1..n) {
      p.color = if (i == cur) accent else FAINT
      c.drawCircle(x0 + (i - 1) * gap, H - 10f, if (i == cur) 8f else 6f, p)
    }
  }

  private fun ring(c: Canvas, cx: Float, cy: Float, r: Float, accent: Int) {
    val p = Paint(Paint.ANTI_ALIAS_FLAG).apply {
      style = Paint.Style.STROKE
      strokeWidth = 3f
      color = Color.argb(120, Color.red(accent), Color.green(accent), Color.blue(accent))
    }
    c.drawCircle(cx, cy, r, p)
  }

  /** Line-art symbol centred on (cx, cy) with half-size [s], drawn with a soft glow under a crisp stroke. */
  private fun glyph(c: Canvas, name: String, cx: Float, cy: Float, s: Float, accent: Int, stroke: Float = 5f) {
    val path = Path()
    val dotsPath = Path()
    when (name) {
      "eye" -> {
        path.moveTo(cx - s, cy)
        path.quadTo(cx, cy - s * 1.15f, cx + s, cy)
        path.quadTo(cx, cy + s * 1.15f, cx - s, cy)
        path.addCircle(cx, cy, s * 0.36f, Path.Direction.CW)
        dotsPath.addCircle(cx, cy, s * 0.14f, Path.Direction.CW)
      }
      "card" -> {
        // one trading card, tilted: rounded frame, art window, two text lines
        val m = android.graphics.Matrix().apply { setRotate(-12f, cx, cy) }
        val card = Path()
        val f = RectF(cx - s * 0.68f, cy - s * 0.95f, cx + s * 0.68f, cy + s * 0.95f)
        card.addRoundRect(f, s * 0.16f, s * 0.16f, Path.Direction.CW)
        card.addRoundRect(RectF(f.left + s * 0.24f, f.top + s * 0.26f, f.right - s * 0.24f, f.top + s * 0.98f),
            s * 0.07f, s * 0.07f, Path.Direction.CW)
        card.moveTo(f.left + s * 0.3f, f.bottom - s * 0.58f); card.lineTo(f.right - s * 0.3f, f.bottom - s * 0.58f)
        card.moveTo(f.left + s * 0.3f, f.bottom - s * 0.32f); card.lineTo(cx + s * 0.05f, f.bottom - s * 0.32f)
        card.transform(m)
        path.addPath(card)
      }
      "tag" -> {
        path.moveTo(cx - s * 0.95f, cy - s * 0.95f)
        path.lineTo(cx - s * 0.05f, cy - s * 0.95f)
        path.lineTo(cx + s * 0.95f, cy + s * 0.05f)
        path.lineTo(cx + s * 0.05f, cy + s * 0.95f)
        path.lineTo(cx - s * 0.95f, cy - s * 0.05f)
        path.close()
        path.addCircle(cx - s * 0.48f, cy - s * 0.48f, s * 0.15f, Path.Direction.CW)
      }
      "captions" -> {
        path.addRoundRect(RectF(cx - s, cy - s * 0.75f, cx + s, cy + s * 0.55f), s * 0.25f, s * 0.25f, Path.Direction.CW)
        path.moveTo(cx - s * 0.35f, cy + s * 0.55f)
        path.lineTo(cx - s * 0.6f, cy + s * 0.95f)
        path.lineTo(cx - s * 0.05f, cy + s * 0.55f)
        path.moveTo(cx - s * 0.55f, cy - s * 0.22f); path.lineTo(cx + s * 0.55f, cy - s * 0.22f)
        path.moveTo(cx - s * 0.55f, cy + s * 0.12f); path.lineTo(cx + s * 0.2f, cy + s * 0.12f)
      }
      "warning" -> {
        path.moveTo(cx, cy - s * 0.95f)
        path.lineTo(cx + s, cy + s * 0.8f)
        path.lineTo(cx - s, cy + s * 0.8f)
        path.close()
        path.moveTo(cx, cy - s * 0.3f); path.lineTo(cx, cy + s * 0.25f)
        dotsPath.addCircle(cx, cy + s * 0.52f, stroke * 0.7f, Path.Direction.CW)
      }
      "brain" -> {
        // side view: a lumpy cerebrum outline, the brain stem, and three folds
        path.moveTo(cx - s * 0.9f, cy + s * 0.15f)
        path.cubicTo(cx - s * 1.05f, cy - s * 0.45f, cx - s * 0.6f, cy - s * 0.85f, cx - s * 0.2f, cy - s * 0.78f)
        path.cubicTo(cx + s * 0.05f, cy - s * 0.98f, cx + s * 0.55f, cy - s * 0.95f, cx + s * 0.7f, cy - s * 0.6f)
        path.cubicTo(cx + s * 1.05f, cy - s * 0.45f, cx + s * 1.05f, cy + s * 0.2f, cx + s * 0.75f, cy + s * 0.35f)
        path.cubicTo(cx + s * 0.6f, cy + s * 0.55f, cx + s * 0.3f, cy + s * 0.55f, cx + s * 0.15f, cy + s * 0.45f)
        path.cubicTo(cx - s * 0.2f, cy + s * 0.65f, cx - s * 0.75f, cy + s * 0.6f, cx - s * 0.9f, cy + s * 0.15f)
        path.close()
        path.moveTo(cx + s * 0.25f, cy + s * 0.5f); path.lineTo(cx + s * 0.4f, cy + s * 0.95f)  // brain stem
        path.moveTo(cx - s * 0.55f, cy - s * 0.35f); path.quadTo(cx - s * 0.2f, cy - s * 0.1f, cx - s * 0.45f, cy + s * 0.25f)
        path.moveTo(cx - s * 0.05f, cy - s * 0.6f); path.quadTo(cx + s * 0.2f, cy - s * 0.25f, cx - s * 0.05f, cy + s * 0.1f)
        path.moveTo(cx + s * 0.45f, cy - s * 0.4f); path.quadTo(cx + s * 0.75f, cy - s * 0.15f, cx + s * 0.5f, cy + s * 0.15f)
      }
      "check" -> {
        path.moveTo(cx - s * 0.7f, cy); path.lineTo(cx - s * 0.2f, cy + s * 0.5f); path.lineTo(cx + s * 0.75f, cy - s * 0.5f)
      }
      "text", "book" -> {
        path.addRoundRect(RectF(cx - s * 0.75f, cy - s * 0.95f, cx + s * 0.75f, cy + s * 0.95f), s * 0.12f, s * 0.12f, Path.Direction.CW)
        for (k in 0..3) {
          val ly = cy - s * 0.5f + k * s * 0.33f
          path.moveTo(cx - s * 0.42f, ly); path.lineTo(cx + if (k == 3) s * 0.1f else s * 0.42f, ly)
        }
      }
      "globe" -> {
        path.addCircle(cx, cy, s * 0.95f, Path.Direction.CW)
        path.addOval(RectF(cx - s * 0.42f, cy - s * 0.95f, cx + s * 0.42f, cy + s * 0.95f), Path.Direction.CW)
        path.moveTo(cx - s * 0.95f, cy); path.lineTo(cx + s * 0.95f, cy)
      }
      "mic" -> {
        path.addRoundRect(RectF(cx - s * 0.32f, cy - s * 0.95f, cx + s * 0.32f, cy + s * 0.25f), s * 0.32f, s * 0.32f, Path.Direction.CW)
        path.addArc(RectF(cx - s * 0.65f, cy - s * 0.4f, cx + s * 0.65f, cy + s * 0.6f), 0f, 180f)
        path.moveTo(cx, cy + s * 0.6f); path.lineTo(cx, cy + s * 0.95f)
      }
      else -> {
        // spark: a four-point star with concave sides, plus a small companion star
        star(path, cx - s * 0.12f, cy + s * 0.08f, s * 0.85f)
        star(path, cx + s * 0.62f, cy - s * 0.6f, s * 0.3f)
      }
    }
    val glow = Paint(Paint.ANTI_ALIAS_FLAG).apply {
      style = Paint.Style.STROKE
      strokeWidth = stroke * 3f
      strokeCap = Paint.Cap.ROUND
      strokeJoin = Paint.Join.ROUND
      color = Color.argb(100, Color.red(accent), Color.green(accent), Color.blue(accent))
      maskFilter = BlurMaskFilter(stroke * 2.4f, BlurMaskFilter.Blur.NORMAL)
    }
    val line = Paint(Paint.ANTI_ALIAS_FLAG).apply {
      style = Paint.Style.STROKE
      strokeWidth = stroke
      strokeCap = Paint.Cap.ROUND
      strokeJoin = Paint.Join.ROUND
      color = accent
    }
    c.drawPath(path, glow)
    c.drawPath(path, line)
    if (!dotsPath.isEmpty) c.drawPath(dotsPath, Paint(Paint.ANTI_ALIAS_FLAG).apply { color = accent })
  }

  private fun star(p: Path, x: Float, y: Float, r: Float) {
    val k = r * 0.18f  // how far the sides bow in
    p.moveTo(x, y - r)
    p.quadTo(x + k, y - k, x + r, y)
    p.quadTo(x + k, y + k, x, y + r)
    p.quadTo(x - k, y + k, x - r, y)
    p.quadTo(x - k, y - k, x, y - r)
    p.close()
  }

  // ------------------------------------------------------------------------------------------------ text fitting

  private class Fitted(val layout: StaticLayout, val height: Float, val size: Float, val fits: Boolean)

  /** Largest size from [start] down to [min] at which [text] fits in [maxLines] lines and [maxH] px; ellipsized at [min]. */
  private fun fit(text: String, width: Int, face: Typeface, color: Int, start: Float, min: Float, maxLines: Int, maxH: Float,
                  center: Boolean = false, ellipsize: Boolean = true): Fitted {
    var size = start
    while (true) {
      val paint = TextPaint(Paint.ANTI_ALIAS_FLAG).apply {
        this.color = color
        textSize = size
        typeface = face
        letterSpacing = if (size >= 70f) -0.01f else 0f  // large type reads better a touch tighter
      }
      val last = size - 2f < min
      val layout = StaticLayout.Builder.obtain(text, 0, text.length, paint, width)
          .setAlignment(if (center) Layout.Alignment.ALIGN_CENTER else Layout.Alignment.ALIGN_NORMAL)
          .setLineSpacing(0f, if (size >= 60f) 0.95f else 1.05f)
          .setIncludePad(false)
          .apply { if (last && ellipsize) setMaxLines(maxLines).setEllipsize(TextUtils.TruncateAt.END) }
          .build()
      val fits = layout.lineCount <= maxLines && layout.height <= maxH && !hasBrokenWord(layout, text)
      if (fits || last) return Fitted(layout, layout.height.toFloat(), size, fits)
      size -= 2f
    }
  }

  /** True when a word was split across lines (a single word wider than the box): shrink rather than break it. */
  private fun hasBrokenWord(layout: StaticLayout, text: String): Boolean =
      (0 until layout.lineCount - 1).any { i ->
        val end = layout.getLineEnd(i)
        end in 1 until text.length && !text[end - 1].isWhitespace() && !text[end].isWhitespace()
      }

  private fun draw(c: Canvas, layout: StaticLayout, x: Float, y: Float) {
    c.save()
    c.translate(x, y)
    layout.draw(c)
    c.restore()
  }

  /** Debug: draw sample cards to [dir] (glance_*.png) to check the design without the glasses. */
  fun writeSamples(dir: java.io.File, samples: List<HudDisplay>) {
    samples.forEachIndexed { i, h ->
      java.io.File(dir, "glance_$i.png").writeBytes(renderPng(h))  // exactly what the glasses receive
    }
  }
}

package com.cardscout.glasses.hardware.meta

import android.graphics.Bitmap
import android.graphics.Color
import java.io.ByteArrayOutputStream
import java.io.DataOutputStream
import java.util.zip.CRC32
import java.util.zip.Deflater

/**
 * Glance cards as small, lossless indexed PNGs.
 *
 * Given a Bitmap, DAT re-encodes it as JPEG (quality 85) when opaque, which smears thin text, and the ~25 KB took ~5 s
 * to reach the glasses over Bluetooth (verified on hardware). Our cards are light drawn on black, so every pixel is
 * close to a dimmed copy of white or of the card's accent colour: a 31-colour palette (black + 15 steps of each)
 * keeps them pixel-exact to the eye at ~7 KB. Sent as a `data:image/png` URI, which DAT passes through untouched.
 */
object PalettePng {
  private const val STEPS = 15

  fun encode(bmp: Bitmap, accent: Int): ByteArray {
    val w = bmp.width
    val h = bmp.height
    val bases = intArrayOf(Color.WHITE, accent)
    // palette: 0 = black, then each base colour at 1/15 … 15/15 brightness
    val pr = IntArray(1 + bases.size * STEPS)
    val pg = IntArray(pr.size)
    val pb = IntArray(pr.size)
    bases.forEachIndexed { bi, c ->
      for (s in 1..STEPS) {
        val i = 1 + bi * STEPS + (s - 1)
        pr[i] = Color.red(c) * s / STEPS
        pg[i] = Color.green(c) * s / STEPS
        pb[i] = Color.blue(c) * s / STEPS
      }
    }
    val px = IntArray(w * h).also { bmp.getPixels(it, 0, w, 0, 0, w, h) }
    val raw = ByteArray((w + 1) * h)
    val cache = HashMap<Int, Byte>(256)
    for (y in 0 until h) {
      raw[y * (w + 1)] = 0  // filter: none
      for (x in 0 until w) {
        val p = px[y * w + x] and 0xFFFFFF
        raw[y * (w + 1) + 1 + x] = cache.getOrPut(p) { nearest(p, pr, pg, pb).toByte() }
      }
    }
    val deflater = Deflater(Deflater.BEST_COMPRESSION)
    deflater.setInput(raw)
    deflater.finish()
    val idat = ByteArrayOutputStream()
    val buf = ByteArray(16384)
    while (!deflater.finished()) idat.write(buf, 0, deflater.deflate(buf))
    deflater.end()

    val out = ByteArrayOutputStream()
    out.write(byteArrayOf(0x89.toByte(), 'P'.code.toByte(), 'N'.code.toByte(), 'G'.code.toByte(), 13, 10, 26, 10))
    chunk(out, "IHDR", ByteArrayOutputStream().also { DataOutputStream(it).apply {
      writeInt(w); writeInt(h); writeByte(8); writeByte(3); writeByte(0); writeByte(0); writeByte(0)
    } }.toByteArray())
    chunk(out, "PLTE", ByteArray(pr.size * 3) { k -> (when (k % 3) { 0 -> pr; 1 -> pg; else -> pb })[k / 3].toByte() })
    chunk(out, "IDAT", idat.toByteArray())
    chunk(out, "IEND", ByteArray(0))
    return out.toByteArray()
  }

  fun dataUri(png: ByteArray): String = "data:image/png;base64," + android.util.Base64.encodeToString(png, android.util.Base64.NO_WRAP)

  private fun nearest(p: Int, pr: IntArray, pg: IntArray, pb: IntArray): Int {
    val r = p shr 16 and 0xFF
    val g = p shr 8 and 0xFF
    val b = p and 0xFF
    var best = 0
    var bestD = Int.MAX_VALUE
    for (i in pr.indices) {
      val dr = r - pr[i]
      val dg = g - pg[i]
      val db = b - pb[i]
      val d = 3 * dr * dr + 4 * dg * dg + 2 * db * db
      if (d < bestD) { bestD = d; best = i }
    }
    return best
  }

  private fun chunk(out: ByteArrayOutputStream, type: String, data: ByteArray) {
    val d = DataOutputStream(out)
    d.writeInt(data.size)
    val t = type.toByteArray(Charsets.US_ASCII)
    d.write(t)
    d.write(data)
    d.writeInt(CRC32().apply { update(t); update(data) }.value.toInt())
  }
}

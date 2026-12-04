package com.cardscout.glasses.api

import com.cardscout.glasses.model.VoiceIntent
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import com.cardscout.glasses.model.GlassesMode
import org.junit.Test

class OkHttpCardScoutApiTest {
  private lateinit var server: MockWebServer
  private var token = "tok_123"
  private var basePathSuffix = ""

  private fun api() =
      OkHttpCardScoutApi(
          configProvider = { ApiConfig(server.url("/").toString().trimEnd('/') + basePathSuffix, token) },
          ioDispatcher = Dispatchers.IO,
      )

  @Before
  fun setUp() {
    server = MockWebServer()
    server.start()
  }

  @After
  fun tearDown() {
    server.shutdown()
  }

  private fun json(body: String, code: Int = 200) =
      MockResponse().setResponseCode(code).setHeader("Content-Type", "application/json").setBody(body)

  @Test
  fun `health parses status and sends bearer token`() = runBlocking {
    server.enqueue(json("""{"status":"ok","version":"0.1.0","db":"ok"}"""))
    val result = api().health()
    val health = (result as ApiResult.Success).value
    assertTrue(health.isOk)
    assertEquals("\"0.1.0\"", health.raw["version"].toString())
    val req = server.takeRequest()
    assertEquals("/api/v1/health", req.path)
    assertEquals("Bearer tok_123", req.getHeader("Authorization"))
  }

  @Test
  fun `create session posts json label`() = runBlocking {
    server.enqueue(json("""{"id":"ses_9","label":"Card show","created_at":"2026-12-01T10:00:00Z"}"""))
    val session = api().createSession("Card show").getOrNull()!!
    assertEquals("ses_9", session.id)
    val req = server.takeRequest()
    assertEquals("POST", req.method)
    assertEquals("/api/v1/sessions", req.path)
    assertEquals("""{"label":"Card show"}""", req.body.readUtf8())
    assertTrue(req.getHeader("Content-Type")!!.startsWith("application/json"))
  }

  @Test
  fun `submit scan sends multipart with all optional fields`() = runBlocking {
    server.enqueue(json(fixture("scan_result_full.json")))
    val jpeg = byteArrayOf(0xFF.toByte(), 0xD8.toByte(), 1, 2, 3, 0xFF.toByte(), 0xD9.toByte())
    val result =
        api().submitScan(
            ScanUpload(
                image = jpeg,
                sessionId = "ses_42",
                askingPriceUsd = 380.0,
                voiceCommand = "how much is this",
                source = ScanSource.GLASSES,
                hint = "Charizard 4/102",
                condition = ConditionHint.LP,
                variant = VariantHint.REVERSE_HOLO,
            ),
        )
    val scan = (result as ApiResult.Success).value
    assertEquals("scn_01HZX", scan.id)

    val req = server.takeRequest()
    assertEquals("/api/v1/scans", req.path)
    val contentType = req.getHeader("Content-Type")!!
    assertTrue(contentType, contentType.startsWith("multipart/form-data"))
    val body = req.body.readUtf8()
    assertTrue(body.contains("""name="image"; filename="scan.jpg""""))
    assertTrue(body.contains("Content-Type: image/jpeg"))
    assertTrue(body.contains("name=\"session_id\"\r\nContent-Length: 6\r\n\r\nses_42"))
    assertTrue(body.contains("name=\"asking_price\"\r\nContent-Length: 3\r\n\r\n380"))
    assertTrue(body.contains("how much is this"))
    assertTrue(body.contains("name=\"source\"\r\nContent-Length: 7\r\n\r\nglasses"))
    assertTrue(body.contains("name=\"hint\"\r\nContent-Length: 15\r\n\r\nCharizard 4/102"))
    assertTrue(body.contains("name=\"condition\"\r\nContent-Length: 2\r\n\r\nLP"))
    assertTrue(body.contains("name=\"variant\"\r\nContent-Length: 12\r\n\r\nreverse_holo"))
    assertEquals(5, scan.displayPages.size)
  }

  @Test
  fun `scan image is fetched as raw bytes`() = runBlocking {
    val jpeg = okio.Buffer().write(byteArrayOf(0xFF.toByte(), 0xD8.toByte(), 9, 0xFF.toByte(), 0xD9.toByte()))
    server.enqueue(MockResponse().setHeader("Content-Type", "image/jpeg").setBody(jpeg))
    val bytes = api().getScanImage("scn_1").getOrNull()!!
    assertEquals(5, bytes.size)
    assertEquals(0xD8.toByte(), bytes[1])
    val req = server.takeRequest()
    assertEquals("/api/v1/scans/scn_1/image", req.path)
    assertEquals("Bearer tok_123", req.getHeader("Authorization"))
  }

  @Test
  fun `scan image 404 is an http error`() = runBlocking {
    server.enqueue(json("""{"detail":"Image not stored"}""", code = 404))
    val result = api().getScanImage("nope") as ApiResult.HttpError
    assertEquals("Image not stored", result.message)
  }

  @Test
  fun `submit scan omits absent optional fields`() = runBlocking {
    server.enqueue(json("""{"id":"s"}"""))
    api().submitScan(ScanUpload(image = byteArrayOf(1), source = ScanSource.PHONE))
    val body = server.takeRequest().body.readUtf8()
    assertTrue(!body.contains("session_id"))
    assertTrue(!body.contains("asking_price"))
    assertTrue(!body.contains("voice_command"))
    assertTrue(body.contains("phone"))
    assertTrue(!body.contains("name=\"hint\""))
    assertTrue(!body.contains("name=\"condition\""))
    assertTrue(!body.contains("name=\"variant\""))
  }

  @Test
  fun `list scans adds query parameters`() = runBlocking {
    server.enqueue(json(fixture("scan_list.json")))
    val scans = api().listScans(sessionId = "ses_42", limit = 20).getOrNull()!!
    assertEquals(2, scans.size)
    assertEquals("/api/v1/scans?session_id=ses_42&limit=20", server.takeRequest().path)
  }

  @Test
  fun `list scans accepts an items wrapper object`() = runBlocking {
    server.enqueue(json("""{"items":[{"id":"a"},{"id":"b"}],"total":2}"""))
    assertEquals(listOf("a", "b"), api().listScans().getOrNull()!!.map { it.id })
  }

  @Test
  fun `get scan encodes the id as a path segment`() = runBlocking {
    server.enqueue(json("""{"id":"scn 1/2"}"""))
    api().getScan("scn 1/2")
    assertEquals("/api/v1/scans/scn%201%2F2", server.takeRequest().path)
  }

  @Test
  fun `voice posts text and decodes response`() = runBlocking {
    server.enqueue(json(fixture("voice_response.json")))
    val voice = api().voice("asking twenty five", "ses_1", "scn_1").getOrNull()!!
    assertEquals(VoiceIntent.SET_ASKING_PRICE, voice.intentValue)
    val req = server.takeRequest()
    assertEquals("/api/v1/voice", req.path)
    assertEquals("""{"text":"asking twenty five","session_id":"ses_1","scan_id":"scn_1","mode":"deals"}""", req.body.readUtf8())
  }

  @Test
  fun `voice in deals mode sends the backend's deals mode`() = runBlocking {
    server.enqueue(json(fixture("voice_response.json")))
    api().voice("list it", null, null, GlassesMode.ITEMS)
    assertTrue(server.takeRequest().body.readUtf8().endsWith(""""mode":"deals"}"""))
  }

  @Test
  fun `item scan uploads the photo and decodes the pages`() = runBlocking {
    server.enqueue(json("""{"id":"scn_9","kind":"item","status":"complete","item":{"what":"lamp"},
      "display":{"headline":"Brass lamp","lines":["Resale ~$45"]},
      "display_pages":[{"headline":"Brass lamp","lines":["Resale ~$45"]},{"headline":"Comps","lines":["12 sold"]}]}"""))
    val r = api().itemScan(byteArrayOf(1, 2, 3), "ses_1").getOrNull()!!
    assertEquals("item", r.kind)
    assertEquals(listOf("Brass lamp", "Comps"), r.pages.map { it.headline })
    val req = server.takeRequest()
    assertEquals("/api/v1/items/scan", req.path)
    val body = req.body.readUtf8()
    assertTrue(body.contains("name=\"image\"") && body.contains("ses_1") && body.contains("glasses"))
  }

  @Test
  fun `http errors surface FastAPI detail`() = runBlocking {
    server.enqueue(json("""{"detail":"Invalid device token"}""", code = 401))
    val result = api().health()
    result as ApiResult.HttpError
    assertEquals(401, result.code)
    assertEquals("Invalid device token", result.message)
    assertEquals("HTTP 401: Invalid device token", result.errorMessage())
  }

  @Test
  fun `validation error list is flattened`() = runBlocking {
    server.enqueue(json("""{"detail":[{"loc":["body","image"],"msg":"field required"}]}""", code = 422))
    val result = api().submitScan(ScanUpload(image = byteArrayOf(1), source = ScanSource.PHONE)) as ApiResult.HttpError
    assertEquals("field required", result.message)
  }

  @Test
  fun `malformed json is a decode error, not a crash`() = runBlocking {
    server.enqueue(json("<html>oops</html>"))
    val result = api().getScan("x")
    assertTrue(result is ApiResult.DecodeError)
  }

  @Test
  fun `missing token is reported before any request`() = runBlocking {
    token = ""
    val result = api().listScans()
    assertTrue(result is ApiResult.NotConfigured)
    assertEquals(0, server.requestCount)
  }

  @Test
  fun `base url path prefix is preserved`() = runBlocking {
    basePathSuffix = "/cardscout/"
    server.enqueue(json("""{"status":"ok"}"""))
    api().health()
    assertEquals("/cardscout/api/v1/health", server.takeRequest().path)
  }

  @Test
  fun `network failure maps to NetworkError`() = runBlocking {
    val deadUrl = server.url("/").toString()
    server.shutdown()
    val result = OkHttpCardScoutApi(configProvider = { ApiConfig(deadUrl, token) }).health()
    assertTrue(result.toString(), result is ApiResult.NetworkError)
    assertNull(result.getOrNull())
  }

  @Test
  fun `price formatting has no exponent or trailing zeros`() {
    assertEquals("12.5", OkHttpCardScoutApi.formatPrice(12.5))
    assertEquals("40", OkHttpCardScoutApi.formatPrice(40.0))
    assertEquals("1250000", OkHttpCardScoutApi.formatPrice(1.25e6))
  }
}

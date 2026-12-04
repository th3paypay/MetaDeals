package com.cardscout.glasses.api

import com.cardscout.glasses.model.CaptionChunk
import com.cardscout.glasses.model.CaptionResponse
import com.cardscout.glasses.model.CardScoutJson
import com.cardscout.glasses.model.CreateSessionRequest
import com.cardscout.glasses.model.HealthStatus
import com.cardscout.glasses.model.LifeAnswer
import com.cardscout.glasses.model.GlassesMode
import com.cardscout.glasses.model.ScanResult
import com.cardscout.glasses.model.SessionInfo
import com.cardscout.glasses.model.VoiceRequest
import com.cardscout.glasses.model.VoiceResponse
import java.io.IOException
import java.math.BigDecimal
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withContext
import kotlinx.serialization.KSerializer
import kotlinx.serialization.SerializationException
import kotlinx.serialization.builtins.ListSerializer
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonObject
import okhttp3.Call
import okhttp3.Callback
import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MultipartBody
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response

/**
 * OkHttp implementation of [CardScoutApi].
 *
 * [configProvider] is read on every call so a settings change takes effect immediately.
 */
class OkHttpCardScoutApi(
    private val configProvider: suspend () -> ApiConfig,
    private val client: OkHttpClient = defaultClient(),
    private val ioDispatcher: CoroutineDispatcher = Dispatchers.IO,
) : CardScoutApi {

  override suspend fun health(): ApiResult<HealthStatus> =
      execute(requireAuth = false, build = { url -> get(url, "api/v1/health") }) { body ->
        val obj = CardScoutJson.parseToJsonElement(body).jsonObject
        val status = (obj["status"] as? JsonPrimitive)?.contentOrNull ?: "unknown"
        HealthStatus(status, obj)
      }

  override suspend fun createSession(label: String?): ApiResult<SessionInfo> =
      execute(
          build = { url ->
            postJson(url, "api/v1/sessions", CardScoutJson.encodeToString(CreateSessionRequest.serializer(), CreateSessionRequest(label)))
          },
      ) { body ->
        decode(SessionInfo.serializer(), body)
      }

  override suspend fun submitScan(upload: ScanUpload): ApiResult<ScanResult> =
      execute(
          build = { url ->
            val multipart =
                MultipartBody.Builder().setType(MultipartBody.FORM).apply {
                  addFormDataPart(
                      "image",
                      upload.fileName,
                      upload.image.toRequestBody(upload.mimeType.toMediaType()),
                  )
                  upload.sessionId?.takeIf { it.isNotBlank() }?.let { addFormDataPart("session_id", it) }
                  upload.askingPriceUsd?.let { addFormDataPart("asking_price", formatPrice(it)) }
                  upload.voiceCommand?.takeIf { it.isNotBlank() }?.let { addFormDataPart("voice_command", it) }
                  addFormDataPart("source", upload.source.wireValue)
                  upload.hint?.trim()?.takeIf { it.isNotEmpty() }?.let { addFormDataPart("hint", it) }
                  upload.condition?.let { addFormDataPart("condition", it.wireValue) }
                  upload.variant?.let { addFormDataPart("variant", it.wireValue) }
                }.build()
            Request.Builder().url(url.resolvePath("api/v1/scans")).post(multipart)
          },
      ) { body ->
        decode(ScanResult.serializer(), body)
      }

  override suspend fun listScans(sessionId: String?, limit: Int?): ApiResult<List<ScanResult>> =
      execute(
          build = { url ->
            val target =
                url.resolvePath("api/v1/scans").newBuilder().apply {
                  sessionId?.takeIf { it.isNotBlank() }?.let { addQueryParameter("session_id", it) }
                  limit?.let { addQueryParameter("limit", it.toString()) }
                }.build()
            Request.Builder().url(target).get()
          },
      ) { body ->
        // Accept either a bare array (per contract) or a wrapper object {"items":[...]}.
        val element = CardScoutJson.parseToJsonElement(body)
        val array =
            when (element) {
              is JsonArray -> element
              is JsonObject -> (element["items"] ?: element["scans"]) as? JsonArray
                  ?: throw SerializationException("Expected a JSON array of scans")
              else -> throw SerializationException("Expected a JSON array of scans")
            }
        CardScoutJson.decodeFromJsonElement(ListSerializer(ScanResult.serializer()), array)
      }

  override suspend fun getScan(id: String): ApiResult<ScanResult> =
      execute(build = { url -> Request.Builder().url(url.resolvePath("api/v1/scans").newBuilder().addPathSegment(id).build()).get() }) { body ->
        decode(ScanResult.serializer(), body)
      }

  override suspend fun getScanImage(id: String): ApiResult<ByteArray> =
      executeRaw(
          build = { url ->
            Request.Builder().url(url.resolvePath("api/v1/scans").newBuilder().addPathSegment(id).addPathSegment("image").build()).get()
          },
          accept = "image/jpeg, image/*",
      )

  override suspend fun voice(text: String, sessionId: String?, scanId: String?, mode: GlassesMode): ApiResult<VoiceResponse> =
      execute(
          build = { url ->
            postJson(url, "api/v1/voice", CardScoutJson.encodeToString(VoiceRequest.serializer(), VoiceRequest(text, sessionId, scanId, mode.voiceWire)))
          },
      ) { body ->
        decode(VoiceResponse.serializer(), body)
      }

  override suspend fun life(text: String, image: ByteArray?, sessionId: String?): ApiResult<LifeAnswer> =
      execute(
          build = { url ->
            val multipart =
                MultipartBody.Builder().setType(MultipartBody.FORM).apply {
                  addFormDataPart("text", text)
                  image?.let { addFormDataPart("image", "look.jpg", it.toRequestBody("image/jpeg".toMediaType())) }
                  sessionId?.takeIf { it.isNotBlank() }?.let { addFormDataPart("session_id", it) }
                  addFormDataPart("source", "glasses")
                }.build()
            Request.Builder().url(url.resolvePath("api/v1/life")).post(multipart)
          },
      ) { body ->
        decode(LifeAnswer.serializer(), body)
      }

  override suspend fun itemScan(image: ByteArray, sessionId: String?): ApiResult<LifeAnswer> = photoPost("api/v1/items/scan", "item.jpg", image, sessionId)

  override suspend fun shelfScan(image: ByteArray, sessionId: String?): ApiResult<LifeAnswer> = photoPost("api/v1/items/aisle", "shelf.jpg", image, sessionId)

  private suspend fun photoPost(path: String, name: String, image: ByteArray, sessionId: String?): ApiResult<LifeAnswer> =
      execute(
          build = { url ->
            val multipart =
                MultipartBody.Builder().setType(MultipartBody.FORM).apply {
                  addFormDataPart("image", name, image.toRequestBody("image/jpeg".toMediaType()))
                  sessionId?.takeIf { it.isNotBlank() }?.let { addFormDataPart("session_id", it) }
                  addFormDataPart("source", "glasses")
                }.build()
            Request.Builder().url(url.resolvePath(path)).post(multipart)
          },
      ) { body ->
        decode(LifeAnswer.serializer(), body)
      }

  override suspend fun captions(streamId: String?, pcm16: ByteArray, translateTo: String?, final: Boolean): ApiResult<CaptionResponse> =
      execute(
          build = { url ->
            val body = CaptionChunk(streamId, java.util.Base64.getEncoder().encodeToString(pcm16), translateTo, final)
            postJson(url, "api/v1/captions", CardScoutJson.encodeToString(CaptionChunk.serializer(), body))
          },
      ) { body ->
        decode(CaptionResponse.serializer(), body)
      }

  override suspend fun stopCaptions(streamId: String): ApiResult<Unit> =
      execute(build = { url -> postJson(url, "api/v1/captions/$streamId/stop", "{}") }) { }

  override suspend fun chat(text: String, image: ByteArray?): ApiResult<LifeAnswer> =
      execute(
          build = { url ->
            val multipart =
                MultipartBody.Builder().setType(MultipartBody.FORM).apply {
                  addFormDataPart("text", text)
                  image?.let { addFormDataPart("image", "chat.jpg", it.toRequestBody("image/jpeg".toMediaType())) }
                }.build()
            Request.Builder().url(url.resolvePath("api/v1/chat")).post(multipart)
          },
      ) { body ->
        decode(LifeAnswer.serializer(), body)
      }

  override suspend fun getChat(id: String): ApiResult<LifeAnswer> =
      execute(build = { url -> Request.Builder().url(url.resolvePath("api/v1/chat").newBuilder().addPathSegment(id).build()).get() }) { body ->
        decode(LifeAnswer.serializer(), body)
      }

  override suspend fun getLife(id: String): ApiResult<LifeAnswer> =
      execute(build = { url -> Request.Builder().url(url.resolvePath("api/v1/life").newBuilder().addPathSegment(id).build()).get() }) { body ->
        decode(LifeAnswer.serializer(), body)
      }

  // ---------------------------------------------------------------------------------------------

  private suspend fun <T> execute(
      requireAuth: Boolean = true,
      build: (HttpUrl) -> Request.Builder,
      parse: (String) -> T,
  ): ApiResult<T> {
    val config = configProvider()
    val base =
        config.baseUrl.trim().takeIf { it.isNotEmpty() }?.toHttpUrlOrNull()
            ?: return ApiResult.NotConfigured(
                "Backend base URL is not set or invalid (\"${config.baseUrl}\"). Set it in Settings.")
    if (requireAuth && config.deviceToken.isBlank()) {
      return ApiResult.NotConfigured("Device token is not set. Create one in the admin dashboard and paste it in Settings.")
    }
    val request =
        build(base)
            .apply {
              if (config.deviceToken.isNotBlank()) header("Authorization", "Bearer ${config.deviceToken.trim()}")
              header("Accept", "application/json")
            }
            .build()

    val response =
        try {
          client.newCall(request).await()
        } catch (e: IOException) {
          return ApiResult.NetworkError(e.message ?: e.javaClass.simpleName, e)
        }

    return withContext(ioDispatcher) {
      response.use { resp ->
        val body =
            try {
              resp.body?.string().orEmpty()
            } catch (e: IOException) {
              return@withContext ApiResult.NetworkError(e.message ?: "Failed reading body", e)
            }
        if (!resp.isSuccessful) {
          ApiResult.HttpError(resp.code, extractErrorMessage(body) ?: resp.message.ifBlank { "HTTP ${resp.code}" }, body)
        } else {
          try {
            ApiResult.Success(parse(body))
          } catch (e: SerializationException) {
            ApiResult.DecodeError(e.message ?: "Invalid JSON", body)
          } catch (e: IllegalArgumentException) {
            ApiResult.DecodeError(e.message ?: "Invalid JSON", body)
          }
        }
      }
    }
  }

  /** Like [execute] but returns the raw body bytes (used for images). */
  private suspend fun executeRaw(build: (HttpUrl) -> Request.Builder, accept: String): ApiResult<ByteArray> {
    val config = configProvider()
    val base =
        config.baseUrl.trim().takeIf { it.isNotEmpty() }?.toHttpUrlOrNull()
            ?: return ApiResult.NotConfigured("Backend base URL is not set or invalid (\"${config.baseUrl}\"). Set it in Settings.")
    if (config.deviceToken.isBlank()) return ApiResult.NotConfigured("Device token is not set.")
    val request = build(base).header("Authorization", "Bearer ${config.deviceToken.trim()}").header("Accept", accept).build()
    val response =
        try {
          client.newCall(request).await()
        } catch (e: IOException) {
          return ApiResult.NetworkError(e.message ?: e.javaClass.simpleName, e)
        }
    return withContext(ioDispatcher) {
      response.use { resp ->
        try {
          if (!resp.isSuccessful) {
            val text = resp.body?.string().orEmpty()
            ApiResult.HttpError(resp.code, extractErrorMessage(text) ?: "HTTP ${resp.code}", text)
          } else {
            ApiResult.Success(resp.body?.bytes() ?: ByteArray(0))
          }
        } catch (e: IOException) {
          ApiResult.NetworkError(e.message ?: "Failed reading body", e)
        }
      }
    }
  }

  private fun get(base: HttpUrl, path: String) = Request.Builder().url(base.resolvePath(path)).get()

  private fun postJson(base: HttpUrl, path: String, json: String): Request.Builder =
      Request.Builder().url(base.resolvePath(path)).post(json.toRequestBody(JSON))

  private fun <T> decode(serializer: KSerializer<T>, body: String): T = CardScoutJson.decodeFromString(serializer, body)

  companion object {
    private val JSON = "application/json; charset=utf-8".toMediaType()

    fun defaultClient(): OkHttpClient =
        OkHttpClient.Builder()
            .connectTimeout(10, TimeUnit.SECONDS)
            // Card identification + market lookups on the backend can take a while.
            .readTimeout(120, TimeUnit.SECONDS)
            .writeTimeout(60, TimeUnit.SECONDS)
            .build()

    /** Plain decimal, no exponent, e.g. 12.5 -> "12.5", 40.0 -> "40". */
    fun formatPrice(value: Double): String = BigDecimal.valueOf(value).stripTrailingZeros().toPlainString()

    /** Appends [path] segments to the base URL, preserving any path prefix on the base. */
    fun HttpUrl.resolvePath(path: String): HttpUrl =
        newBuilder().apply {
          // Drop a trailing empty segment from "http://host:8088/" so we don't produce "//api".
          if (pathSegments.lastOrNull() == "") removePathSegment(pathSegments.size - 1)
          addPathSegments(path)
        }.build()

    /** FastAPI returns {"detail": "..."} or {"detail": [{"msg": ...}]}; also accept {"error": "..."}. */
    fun extractErrorMessage(body: String): String? =
        try {
          val obj = CardScoutJson.parseToJsonElement(body) as? JsonObject ?: return null
          when (val detail = obj["detail"] ?: obj["error"] ?: obj["message"]) {
            is JsonPrimitive -> detail.contentOrNull
            is JsonArray ->
                detail.mapNotNull { (it as? JsonObject)?.get("msg")?.let { m -> (m as? JsonPrimitive)?.contentOrNull } }
                    .joinToString("; ")
                    .ifBlank { detail.toString() }
            null -> null
            else -> detail.toString()
          }
        } catch (_: Exception) {
          body.take(200).ifBlank { null }
        }
  }
}

private suspend fun Call.await(): Response = suspendCancellableCoroutine { cont ->
  enqueue(
      object : Callback {
        override fun onFailure(call: Call, e: IOException) {
          if (!cont.isCancelled) cont.resumeWith(Result.failure(e))
        }

        override fun onResponse(call: Call, response: Response) {
          cont.resumeWith(Result.success(response))
        }
      },
  )
  cont.invokeOnCancellation { runCatching { cancel() } }
}


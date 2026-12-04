package com.cardscout.glasses.data

import android.content.Context
import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.booleanPreferencesKey
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.stringPreferencesKey
import androidx.datastore.preferences.preferencesDataStore
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.map

private val Context.settingsStore: DataStore<Preferences> by preferencesDataStore(name = "cardscout_settings")

data class AppSettings(
    val baseUrl: String,
    val deviceToken: String,
    val useRealGlasses: Boolean,
    val usePhoneSpeechWithSimulator: Boolean,
    val sessionId: String?,
    val sessionLabel: String?,
    val mode: String = "life",
)

/** Persists backend URL, device token and toggles in Jetpack DataStore. */
class SettingsRepository(
    context: Context,
    private val defaultBaseUrl: String,
    private val defaultUseRealGlasses: Boolean,
) {
  private val store = context.applicationContext.settingsStore

  private object Keys {
    val baseUrl = stringPreferencesKey("base_url")
    val token = stringPreferencesKey("device_token")
    val useReal = booleanPreferencesKey("use_real_glasses")
    val phoneSpeech = booleanPreferencesKey("phone_speech_with_simulator")
    val sessionId = stringPreferencesKey("session_id")
    val sessionLabel = stringPreferencesKey("session_label")
    val mode = stringPreferencesKey("glasses_mode")
  }

  val settings: Flow<AppSettings> =
      store.data.map { p ->
        AppSettings(
            baseUrl = p[Keys.baseUrl] ?: defaultBaseUrl,
            deviceToken = p[Keys.token] ?: "",
            useRealGlasses = p[Keys.useReal] ?: defaultUseRealGlasses,
            usePhoneSpeechWithSimulator = p[Keys.phoneSpeech] ?: false,
            sessionId = p[Keys.sessionId],
            sessionLabel = p[Keys.sessionLabel],
            mode = p[Keys.mode] ?: "life",
        )
      }

  suspend fun current(): AppSettings = settings.first()

  suspend fun setBackend(baseUrl: String, token: String) {
    store.edit {
      it[Keys.baseUrl] = baseUrl.trim()
      it[Keys.token] = token.trim()
    }
  }

  suspend fun setUseRealGlasses(value: Boolean) {
    store.edit { it[Keys.useReal] = value }
  }

  suspend fun setPhoneSpeechWithSimulator(value: Boolean) {
    store.edit { it[Keys.phoneSpeech] = value }
  }

  suspend fun setMode(mode: String) {
    store.edit { it[Keys.mode] = mode }
  }

  suspend fun setSession(id: String?, label: String?) {
    store.edit {
      if (id == null) it.remove(Keys.sessionId) else it[Keys.sessionId] = id
      if (label == null) it.remove(Keys.sessionLabel) else it[Keys.sessionLabel] = label
    }
  }
}

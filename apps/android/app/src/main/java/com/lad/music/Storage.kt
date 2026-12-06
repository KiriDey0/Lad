// SPDX-License-Identifier: AGPL-3.0-only
package com.lad.music

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec
import org.json.*

internal data class SavedQueue(
    val tracks: List<Track> = emptyList(),
    val index: Int = -1,
    val wave: WaveConfig? = null,
    val progress: WaveProgress? = null,
    val startedSessions: Set<String> = emptySet(),
)

class Storage(private val context: Context) {
    private val prefs = context.getSharedPreferences("lad", Context.MODE_PRIVATE)
    private val progressPrefs = context.getSharedPreferences("lad-progress", Context.MODE_PRIVATE)
    private val writtenTracks = linkedMapOf<String, Pair<List<Track>, Boolean>>()

    private fun key(): SecretKey {
        val store = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        return (store.getKey("lad-token", null) as? SecretKey)
            ?: KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore")
                .apply {
                    init(
                        KeyGenParameterSpec.Builder(
                                "lad-token",
                                KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT,
                            )
                            .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                            .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                            .build()
                    )
                }
                .generateKey()
    }

    fun token(): String {
        val saved = prefs.getString("session", null) ?: return ""
        val parts = saved.split('.')
        require(parts.size == 2)
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(
            Cipher.DECRYPT_MODE,
            key(),
            GCMParameterSpec(128, Base64.decode(parts[0], Base64.NO_WRAP)),
        )
        return String(cipher.doFinal(Base64.decode(parts[1], Base64.NO_WRAP)))
    }

    fun token(value: String) {
        if (value.isBlank()) {
            prefs.edit().remove("session").apply()
            return
        }
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.ENCRYPT_MODE, key())
        val iv = Base64.encodeToString(cipher.iv, Base64.NO_WRAP)
        val encrypted = Base64.encodeToString(cipher.doFinal(value.toByteArray()), Base64.NO_WRAP)
        check(prefs.edit().putString("session", "$iv.$encrypted").commit()) {
            "Не удалось сохранить сессию"
        }
    }

    fun settings() =
        Settings(
            prefs.getBoolean("oled", false),
            prefs.getBoolean("glass", true),
            prefs.getBoolean("tinted", false),
            prefs.getLong("accent", 0xFFE2E6EC),
            prefs.getFloat("scale", 1f).coerceIn(.85f, 1.2f),
            prefs.getBoolean("blockExplicit", false),
            prefs.getLong("lyricOffset", 0),
            prefs.getBoolean("syncVolume", true),
            prefs.getFloat("waveIntensity", 100f).let { if(it.isFinite())it.coerceIn(0f,100f)else 100f },
            prefs.getFloat("waveSmoothing", 50f).let { if(it.isFinite())it.coerceIn(0f,100f)else 50f },
            LockScreenSettings.parse(prefs.getString("lockScreen", null)),
            prefs.getBoolean("audioEnabled", true),
            prefs.getString("audioPreset", "warm") ?: "warm",
            prefs.getFloat("audioPreampDb", -1f),
            prefs.getBoolean("classicDesign", false),
            runCatching { JSONArray(prefs.getString("audioBands", "") ?: "").let { (0 until it.length()).map { n -> it.optDouble(n, 0.0).toFloat() } }.takeIf { it.size == 10 } }.getOrNull()
                ?: Settings().audioBands,
            when (prefs.getString("downloadQuality", null)) {
                "LOW", "MEDIUM" -> DownloadQuality.LOW
                else -> DownloadQuality.HIGH
            },
        )

    fun settings(s: Settings) {
        prefs
            .edit()
            .putBoolean("oled", s.oled)
            .putBoolean("classicDesign", s.classicDesign)
            .putBoolean("glass", s.glass)
            .putBoolean("tinted", s.tinted)
            .putLong("accent", s.accent)
            .putFloat("scale", s.scale)
            .putBoolean("blockExplicit", s.blockExplicit)
            .putBoolean("syncVolume", s.syncVolume)
            .putString("downloadQuality", s.downloadQuality.name)
            .putFloat("waveIntensity", s.waveIntensity)
            .putFloat("waveSmoothing", s.waveSmoothing)
            .putLong("lyricOffset", s.lyricOffsetMs)
            .putString("lockScreen", s.lockScreen.json().toString())
            .putBoolean("audioEnabled", s.audioEnabled)
            .putString("audioPreset", s.audioPreset)
            .putFloat("audioPreampDb", s.audioPreampDb)
            .putString("audioBands", JSONArray(s.audioBands).toString())
            .apply()
    }

    internal fun queue(uid: String): SavedQueue = runCatching {
        val stored = prefs.all
        val composition = stored["queue:$uid"] as? String ?: return@runCatching SavedQueue()
        val separateCursor = stored["queueCursor:$uid"] as? String
        val legacy = if (separateCursor == null) JSONObject(composition) else null
        val cursor = separateCursor?.let(::JSONObject) ?: checkNotNull(legacy)
        val items = legacy?.array("tracks") ?: JSONArray(composition)
        val wave = cursor.optJSONObject("wave")?.let(WaveConfig::read)
        val index = cursor.optInt("index", -1)
        val tracks = items.objects().map { item ->
            val t = Track.fromJson(item)
            val ref = if (wave != null) item.optJSONObject("waveRef") else null
            val session = ref?.optString("session").orEmpty()
            val batch = ref?.optString("batch").orEmpty()
            if (session.isNotBlank() && batch.isNotBlank()) t.copy(waveRef = WaveTrackRef(session, batch)) else t
        }
        val progress = cursor.optJSONObject("progress")?.let(WaveProgress::read)
        val checkpoint = (progressPrefs.getString(uid, null) ?: prefs.getString("waveProgress:$uid", null))?.let {
            runCatching { WaveProgress.read(JSONObject(it)) }.getOrNull()
        }
        val latest = checkpoint?.takeIf { progress != null && it.playId == progress.playId &&
            it.updatedAt >= progress.updatedAt } ?: progress
        val started = cursor.optJSONArray("startedSessions") ?: JSONArray()
        SavedQueue(tracks, index, wave, latest, (0 until started.length()).map { started.optString(it) }.toSet())
    }.getOrDefault(SavedQueue())

    /** Called by the engine's single IO writer. The cursor and a changed composition commit together. */
    internal fun writeQueue(uid: String, saved: SavedQueue) {
        val wave = saved.wave
        val cursor = JSONObject().put("index", saved.index)
        if (wave != null) {
            cursor.put("wave", wave.json()).put("progress", saved.progress?.json())
                .put("startedSessions", JSONArray(saved.startedSessions.toList().takeLast(64)))
        }
        val editor = prefs.edit().putString("queueCursor:$uid", cursor.toString())
        val composition = saved.tracks to (wave != null)
        if (writtenTracks[uid] != composition || !prefs.contains("queueCursor:$uid")) {
            val items = saved.tracks.map { t ->
                t.json().apply {
                    if (wave != null) t.waveRef?.let { ref ->
                        put("waveRef", JSONObject().put("session", ref.session).put("batch", ref.batch))
                    }
                }
            }
            editor.putString("queue:$uid", JSONArray(items).toString())
            writtenTracks.remove(uid)
            writtenTracks[uid] = composition
            if (writtenTracks.size > 3) writtenTracks.remove(writtenTracks.keys.first())
        }
        editor.apply()
    }

    internal fun saveWaveProgress(uid: String, progress: WaveProgress) {
        progressPrefs.edit().putString(uid, progress.json().toString()).apply()
    }

    internal fun waveRecent(uid: String, mode: String): MutableList<String> =
        JSONArray(prefs.getString("waveRecent:$uid:$mode", "[]"))
            .let { values -> (0 until values.length()).mapNotNull { values.optString(it).takeIf(String::isNotBlank) } }
            .takeLast(WAVE_HISTORY).toMutableList()

    internal fun saveWaveRecent(uid: String, mode: String, tracks: List<String>) {
        prefs.edit().putString("waveRecent:$uid:$mode", JSONArray(tracks).toString()).apply()
    }

    fun host(uid: String, id: String) = prefs.getString("host:$uid:$id", "").orEmpty()

    fun host(uid: String, id: String, value: String) {
        prefs.edit().putString("host:$uid:$id", value).apply()
    }
}

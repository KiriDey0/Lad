// SPDX-License-Identifier: AGPL-3.0-only
package com.lad.music

import kotlinx.coroutines.CancellationException

import org.json.JSONArray
import org.json.JSONObject

internal class YandexWaveSource(private val api: YandexApi, private val initial: WaveConfig) {
    private var filter = initial.filter
    private var session = initial.session
    private var bundleFeedback = true
    private val pendingFeedback = mutableListOf<Pair<String, JSONObject>>()

    fun configuration() = initial.copy(session = session, filter = filter)

    fun hasFeedback() = pendingFeedback.isNotEmpty()

    private fun takeFeedback(id: String): List<JSONObject> {
        val events = pendingFeedback.filter { it.first == id }.map { it.second }
        pendingFeedback.removeAll { it.first == id }
        return events
    }

    suspend fun fetch(queue: List<String>, blockExplicit: Boolean): List<Track> {
        if (filter != blockExplicit) {
            filter = blockExplicit
            session = null
        }
        val current = session
        val path = if (current == null) "/rotor/session/new" else "/rotor/session/${encode(current)}/tracks"
        val body = JSONObject().put("queue", JSONArray(queue))
        if (current == null) {
            body.put("seeds", JSONArray(initial.seeds))
                .put("allowExplicit", !blockExplicit)
                .put("includeTracksInResponse", true)
        }
        val events = if (current != null && bundleFeedback) takeFeedback(current) else emptyList()
        if (events.isNotEmpty()) body.put("feedbacks", JSONArray(events))
        val response = try {
            try {
                api.rawJson(api.base + path, body)
            } catch (e: ApiError) {
                if (current == null || events.isEmpty() || e.code != 400) throw e
                bundleFeedback = false
                pendingFeedback.addAll(0, events.map { current to it })
                body.remove("feedbacks")
                api.rawJson(api.base + path, body)
            }
        } catch (e: ApiError) {
            if (current == null || e.code != 404) throw e
            session = null
            return emptyList()
        }
        val result = response.optJSONObject("result") ?: response
        if (result.optBoolean("unknownSession")) {
            session = null
            return emptyList()
        }
        val id = current ?: result.optString("radioSessionId").takeIf { it.isNotBlank() }
            ?: error("Яндекс не создал сессию «Моей волны».")
        session = id.takeUnless { result.optBoolean("terminated") }
        val batch = result.optString("batchId").takeIf { it.isNotBlank() } ?: return emptyList()
        val ref = WaveTrackRef(id, batch)
        return result.array("sequence").objects()
            .mapNotNull { it.optJSONObject("track") }
            .map { Track.fromApi(it).copy(waveRef = ref) }
    }

    fun queueFeedback(type: String, track: Track, seconds: Double?, timestamp: String) {
        val ref = track.waveRef ?: return
        val event = JSONObject().put("type", type).put("timestamp", timestamp)
        if (type != "radioStarted") event.put("trackId", track.id)
        if (seconds != null) event.put("totalPlayedSeconds", seconds.coerceAtLeast(0.0))
        val origin = if (BuildConfig.APPLICATION_ID.startsWith("com.lad.music.tv")) "lad-tv" else "lad-android"
        val body = JSONObject().put("event", event).put("batchId", ref.batch).put("from", origin)
        pendingFeedback += ref.session to body
        while (pendingFeedback.size > 128) pendingFeedback.removeAt(0)
    }

    suspend fun flushFeedback(valid: () -> Boolean): Boolean {
        var success = true
        while (hasFeedback() && valid()) {
            val id = pendingFeedback.first().first
            val events = takeFeedback(id)
            val path = api.base + "/rotor/session/${encode(id)}/feedback"
            try {
                val response = if (events.size == 1) api.rawJson(path, events.single(), 3000)
                else api.rawJson(path + "s", JSONObject().put("feedbacks", JSONArray(events)), 3000)
                if (response.has("error")) success = false
            } catch (e: CancellationException) {
                throw e
            } catch (_: Exception) {
                // A timeout leaves delivery ambiguous. Do not send the same events twice.
                success = false
            }
        }
        return success
    }
}

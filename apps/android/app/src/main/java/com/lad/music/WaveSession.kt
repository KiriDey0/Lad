// SPDX-License-Identifier: AGPL-3.0-only
package com.lad.music

import java.util.UUID

import kotlinx.coroutines.Job
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import org.json.JSONArray
import org.json.JSONObject

internal const val WAVE_AHEAD = 4
internal const val WAVE_HISTORY = 50

data class WaveTrackRef(val session: String, val batch: String)

internal data class WaveConfig(
    val seeds: List<String>,
    val mode: String,
    val session: String? = null,
    val filter: Boolean? = null,
) {
    fun json() = JSONObject().put("seeds", JSONArray(seeds)).put("mode", mode)
        .put("session", session).put("filter", filter)

    companion object {
        fun read(json: JSONObject): WaveConfig? {
            val values = json.optJSONArray("seeds") ?: return null
            val seeds = (0 until values.length()).map { values.optString(it) }
            val mode = json.optString("mode")
            if (mode.isBlank() || seeds.size !in 1..4 || seeds.first() != "user:onyourwave" ||
                seeds.any { it.isBlank() || it.length > 256 }) return null
            return WaveConfig(seeds, mode, json.optString("session").takeIf { it.isNotBlank() },
                if (json.has("filter")) json.optBoolean("filter") else null)
        }
    }
}

internal data class WaveProgress(
    val playId: String,
    val position: Long,
    val played: Long,
    val started: Boolean,
    val ended: Boolean,
    val updatedAt: Long,
) {
    fun json() = JSONObject().put("playId", playId).put("position", position).put("played", played)
        .put("started", started).put("ended", ended).put("updatedAt", updatedAt)

    companion object {
        fun read(json: JSONObject) = json.optString("playId").takeIf { it.isNotBlank() }?.let {
            WaveProgress(it, json.optLong("position").coerceAtLeast(0), json.optLong("played").coerceAtLeast(0),
                json.optBoolean("started"), json.optBoolean("ended"), json.optLong("updatedAt"))
        }
    }
}

internal fun waveTrackKey(id: String) = id.substringBefore(':')

internal class WaveSession(
    private val fetch: suspend (List<String>, Boolean) -> List<Track>,
    private val recent: MutableList<String>,
    private val saveRecent: (List<String>) -> Unit,
    val source: YandexWaveSource? = null,
) {
    private val lock = Mutex()
    private val reserve = mutableListOf<Track>()
    private val rejected = mutableListOf<String>()
    private var filter: Boolean? = null
    var refillJob: Job? = null
    var feedbackJob: Job? = null

    fun remember(id: String) {
        recent.removeAll { waveTrackKey(it) == waveTrackKey(id) }
        recent.add(id)
        while (recent.size > WAVE_HISTORY) recent.removeAt(0)
        saveRecent(recent)
    }

    suspend fun fill(
        visible: () -> List<Track>,
        needed: () -> Int,
        blockExplicit: Boolean,
        maxBatches: Int,
        valid: () -> Boolean,
        startEarly: Boolean = false,
    ): List<Track> = lock.withLock {
        if (!valid()) return emptyList()
        if (filter != blockExplicit) {
            filter = blockExplicit
            rejected.clear()
        }
        repeat(maxBatches + 1) { attempt ->
            val ids = recent + visible().map { it.id }
            val keys = ids.mapTo(mutableSetOf(), ::waveTrackKey)
            reserve.removeAll { waveTrackKey(it.id) in keys || (blockExplicit && it.explicit) }
            val count = needed()
            if (reserve.size >= count || (startEarly && reserve.isNotEmpty()) || attempt == maxBatches) {
                val additions = reserve.take(count)
                reserve.subList(0, additions.size).clear()
                return additions
            }
            val queue = (ids + reserve.map { it.id } + rejected).distinctBy(::waveTrackKey)
            val seen = queue.mapTo(mutableSetOf(), ::waveTrackKey)
            val tracks = fetch(queue, blockExplicit)
            for (track in tracks) {
                val key = waveTrackKey(track.id)
                if (key.isBlank() || !seen.add(key)) continue
                if (!track.available || (blockExplicit && track.explicit)) rejected += track.id
                else reserve += track
            }
            while (rejected.size > WAVE_HISTORY) rejected.removeAt(0)
            if (!valid()) return emptyList()
        }
        emptyList()
    }
}

internal class WavePlayback(val track: Track, restored: WaveProgress? = null) {
    private val playId = restored?.playId ?: UUID.randomUUID().toString()
    private var playedMs = restored?.played ?: 0L
    private var playingSince: Long? = null
    var started = restored?.started ?: false
        private set
    var ended = restored?.ended ?: false
        private set

    private fun played(now: Long) = playedMs + (playingSince?.let { now - it } ?: 0L)

    fun seconds(now: Long) = played(now) / 1000.0

    fun progress(position: Long, now: Long) =
        WaveProgress(playId, position, played(now), started, ended, System.currentTimeMillis())

    fun matches(other: Track) = track.id == other.id && track.waveRef == other.waveRef &&
        track.queueEntryId == other.queueEntryId

    fun update(playing: Boolean, now: Long): Boolean {
        if (playing && !ended) {
            if (playingSince == null) playingSince = now
            if (!started) {
                started = true
                return true
            }
        } else {
            playingSince?.let { playedMs += now - it }
            playingSince = null
        }
        return false
    }

    fun finish(now: Long, skipped: Boolean = false): Double? {
        if (ended || (!started && !skipped)) return null
        update(false, now)
        ended = true
        return seconds(now)
    }
}

enum class StationReport {
    EXPECTED,
    STARTING,
    CONTINUATION_START,
    CONTINUATION_WAIT,
    EXTERNAL,
}

/** Distinguishes repeated native continuation reports from a separate user change. */
class StationContinuity {
    var pending: String? = null
        private set

    fun reset() {
        pending = null
    }

    fun classify(
        id: String,
        expected: String,
        owned: Boolean,
        starting: Boolean,
        nearEnd: Boolean,
    ): StationReport {
        if (!owned || id.isBlank() || expected.isBlank() || id == expected) {
            reset()
            return StationReport.EXPECTED
        }
        if (id == pending) return StationReport.CONTINUATION_WAIT
        if (pending != null) {
            reset()
            return StationReport.EXTERNAL
        }
        if (starting) return StationReport.STARTING
        if (nearEnd) {
            pending = id
            return StationReport.CONTINUATION_START
        }
        return StationReport.EXTERNAL
    }
}

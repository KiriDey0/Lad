// SPDX-License-Identifier: AGPL-3.0-only
package com.lad.music

import android.content.Context
import android.net.Uri
import android.util.AtomicFile
import android.media.MediaMetadataRetriever
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.DeleteOutline
import androidx.compose.material.icons.outlined.Download
import androidx.compose.material.icons.outlined.HourglassTop
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import java.io.File
import java.io.IOException
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject

internal data class SavedCollection(val card: Card, val tracks: List<Track>)
internal data class DownloadCatalog(
    val tracks: List<Track> = emptyList(),
    val collections: List<SavedCollection> = emptyList(),
    val bytes: Long = 0,
)

internal class TrackDownloads(context: Context) {
    private val directory = File(context.filesDir, "downloads")
    private val mutable = MutableStateFlow<Map<String, Boolean>>(emptyMap())
    val states = mutable.asStateFlow()
    private val changes = MutableStateFlow(0)
    val revision = changes.asStateFlow()

    private fun record(file: File, value: JSONObject) {
        val store = AtomicFile(file)
        val out = store.startWrite()
        try {
            out.write(value.toString().toByteArray())
            store.finishWrite(out)
        } catch (error: Exception) {
            store.failWrite(out)
            throw error
        }
    }

    suspend fun catalog(): DownloadCatalog = withContext(Dispatchers.IO) {
        val files = directory.listFiles().orEmpty()
        val tracks = files.asSequence().filter { it.name.endsWith(".track.json") }
            .sortedByDescending(File::lastModified).mapNotNull { entry ->
                runCatching { Track.fromJson(JSONObject(entry.readText())) }.getOrNull()
            }.filter { file(it.id) != null }.toList()
        val stored = files.asSequence().filter { it.name.endsWith(".collection.json") }
            .sortedByDescending(File::lastModified).mapNotNull { entry ->
                runCatching {
                    val data = JSONObject(entry.readText())
                    val card = data.getJSONObject("card")
                    SavedCollection(
                        Card(card.text("id"), card.text("type"), card.text("title"), card.text("subtitle"),
                            owner = card.text("owner"), cover = card.text("cover").ifBlank { null }),
                        data.array("tracks").objects().map(Track::fromJson),
                    )
                }.getOrNull()
            }.toList()
        val knownAlbums = stored.filter { it.card.type == "album" }.mapTo(mutableSetOf()) { it.card.id }
        val albums = tracks.filter { it.albumId.isNotBlank() && it.albumId !in knownAlbums }
            .groupBy { it.albumId }.values.map { album -> SavedCollection(album.first().albumCard(), album) }
        DownloadCatalog(tracks, stored + albums, files.filter { it.isFile && it.extension == "mp3" }.sumOf(File::length))
    }

    suspend fun saveCollection(card: Card, tracks: List<Track>, api: YandexApi, quality: DownloadQuality): Int {
        require(tracks.isNotEmpty()) { "В подборке нет треков" }
        val key = java.util.UUID.nameUUIDFromBytes(card.key.toByteArray()).toString()
        withContext(Dispatchers.IO) {
            check(directory.isDirectory || directory.mkdirs()) { "Не удалось открыть папку загрузок" }
            record(File(directory, "$key.collection.json"), JSONObject()
                .put("card", JSONObject().put("id", card.id).put("type", card.type).put("title", card.title)
                    .put("subtitle", card.subtitle).put("owner", card.owner).put("cover", card.cover))
                .put("tracks", JSONArray(tracks.map { it.json() })))
        }
        changes.value++
        for (track in tracks.distinctBy { it.id.substringBefore(':') }.filter { it.available }) {
            try {
                save(track, api, quality)
            } catch (error: CancellationException) {
                throw error
            } catch (_: Exception) {
                // Keep the ordered snapshot and continue with remaining tracks.
            }
        }
        return withContext(Dispatchers.IO) { tracks.count { file(it.id) != null } }
    }

    fun file(id: String): File? =
        id.substringBefore(':').takeIf { it.matches(Regex("[0-9]{1,32}")) }
            ?.let { File(directory, "$it.mp3") }
            ?.takeIf { it.isFile && it.length() > 0 }

    suspend fun save(track: Track, api: YandexApi, quality: DownloadQuality) {
        val id = track.id.substringBefore(':')
        require(id.matches(Regex("[0-9]{1,32}"))) { "Трек недоступен для скачивания" }
        if (mutable.value[id] == false) return
        if (file(id) != null) {
            withContext(Dispatchers.IO) {
                val metadata = File(directory, "$id.track.json")
                if (!metadata.exists()) record(metadata, track.copy(id = id, queueEntryId = "").json())
            }
            changes.value++
            return
        }
        mutable.value = mutable.value + (id to false)
        try {
            withContext(Dispatchers.IO) {
                check(directory.isDirectory || directory.mkdirs()) { "Не удалось открыть папку загрузок" }
                val temporary = File.createTempFile("$id-", ".part", directory)
                try {
                    api.downloadAudio(id, temporary, quality)
                    val reader = MediaMetadataRetriever()
                    val duration = try {
                        reader.setDataSource(temporary.absolutePath)
                        reader.extractMetadata(MediaMetadataRetriever.METADATA_KEY_DURATION)?.toLongOrNull() ?: 0
                    } finally {
                        reader.release()
                    }
                    if (duration <= 0 || duration + maxOf(3000L, track.durationMs / 20) < track.durationMs)
                        throw IOException("Скачан неполный аудиофайл")
                    record(File(directory, "$id.track.json"), track.copy(id = id, queueEntryId = "").json())
                    check(temporary.renameTo(File(directory, "$id.mp3"))) { "Не удалось сохранить трек" }
                } finally {
                    temporary.delete()
                }
            }
            mutable.value = mutable.value + (id to true)
            changes.value++
        } finally {
            if (mutable.value[id] == false) mutable.value = mutable.value - id
        }
    }

    suspend fun remove(trackId: String) {
        val id = trackId.substringBefore(':')
        require(id.matches(Regex("[0-9]{1,32}"))) { "Некорректный ID трека" }
        if (mutable.value[id] == false) return
        mutable.value = mutable.value + (id to false)
        try {
            withContext(Dispatchers.IO) {
                val audio = File(directory, "$id.mp3")
                check(audio.delete() || !audio.exists()) { "Не удалось удалить скачанный трек" }
                AtomicFile(File(directory, "$id.track.json")).delete()
            }
            changes.value++
        } finally {
            mutable.value = mutable.value - id
        }
    }

    fun uri(id: String): String? = file(id)?.let { Uri.fromFile(it).toString() }
}

@Composable
internal fun TrackDownloadButton(track: Track, state: MusicState, engine: MusicEngine) {
    val states by engine.trackDownloads.states.collectAsStateWithLifecycle()
    val id = track.id.substringBefore(':')
    val busy = states[id] == false
    val saved = states[id] == true || engine.trackDownloads.file(id) != null
    Tool(
        if (busy) Icons.Outlined.HourglassTop else if (saved) Icons.Outlined.DeleteOutline else Icons.Outlined.Download,
        if (busy) "Обработка загрузки" else if (saved) "Удалить скачанный трек" else "Скачать трек",
        enabled = !busy && (saved || (!state.demo && state.profile != null && track.available)),
        active = saved && !busy,
        onClick = {
            engine.task {
                if (saved) {
                    engine.trackDownloads.remove(track.id)
                    engine.notice("Скачанный трек удалён")
                } else {
                    engine.trackDownloads.save(track, engine.api, state.settings.downloadQuality)
                    engine.notice("Трек скачан")
                }
            }
        },
    )
}

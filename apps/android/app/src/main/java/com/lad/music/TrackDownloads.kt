// SPDX-License-Identifier: AGPL-3.0-only
package com.lad.music

import android.app.job.JobInfo
import android.app.job.JobScheduler
import android.content.ComponentName
import android.content.Context
import android.net.Network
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
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.delay
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.launch
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import okhttp3.OkHttpClient
import java.util.concurrent.TimeUnit
import org.json.JSONArray
import org.json.JSONObject

internal data class SavedCollection(val card: Card, val tracks: List<Track>)
internal data class DownloadCatalog(
    val tracks: List<Track> = emptyList(),
    val collections: List<SavedCollection> = emptyList(),
    val bytes: Long = 0,
    val pendingCount: Int = 0,
    val failedCount: Int = 0,
    val lastError: String? = null,
)

internal enum class DownloadRun { DONE, RETRY, AUTH_NEEDED }

internal class TrackDownloads(private val context: Context) {
    private val jobs = DownloadQueue(context)
    private val scheduler = context.getSystemService(JobScheduler::class.java)
    private val prefs = context.getSharedPreferences("download-worker", Context.MODE_PRIVATE)
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val runLock = Mutex()
    private val scheduling = Mutex()
    @Volatile private var owner = prefs.getString("account", null)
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
        val account = owner
        val pending = account?.let(jobs::pending).orEmpty()
        val errors = account?.let(jobs::errors).orEmpty()
        DownloadCatalog(tracks, stored + albums, files.filter { it.isFile && it.extension == "mp3" }.sumOf(File::length),
            pending.size, account?.let(jobs::failedCount) ?: 0, errors.values.lastOrNull())
    }

    fun activateAccount(account: String?) {
        val changed = owner != account
        owner = account
        if (changed) {
            prefs.edit().putString("account", account).apply()
            scheduler.cancel(DOWNLOAD_JOB)
            mutable.value = emptyMap()
        }
        kick()
    }

    fun kick(delayMs: Long = 0) {
        scope.launch {
            if (delayMs > 0) delay(delayMs)
            runCatching { schedulePending() }
        }
    }

    suspend fun schedulePending() = withContext(Dispatchers.IO) {
        scheduling.withLock {
            val account = owner ?: return@withLock
            val pending = jobs.pending(account)
            if (owner != account) return@withLock
            mutable.value = pending.associateWith { false }
            changes.update { it + 1 }
            if (pending.isNotEmpty() && scheduler.getPendingJob(DOWNLOAD_JOB) == null) {
                val info = JobInfo.Builder(DOWNLOAD_JOB, ComponentName(context, DownloadJobService::class.java))
                    .setPersisted(true)
                    .setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY)
                    .setBackoffCriteria(15_000, JobInfo.BACKOFF_POLICY_EXPONENTIAL)
                    .build()
                check(scheduler.schedule(info) == JobScheduler.RESULT_SUCCESS) { "Не удалось запланировать загрузку" }
            }
        }
    }

    suspend fun saveCollection(card: Card, tracks: List<Track>, uid: String, quality: DownloadQuality): Int {
        require(tracks.isNotEmpty()) { "В подборке нет треков" }
        val key = java.util.UUID.nameUUIDFromBytes(card.key.toByteArray()).toString()
        val count = withContext(Dispatchers.IO) {
            check(owner == uid) { "Аккаунт изменился" }
            check(directory.isDirectory || directory.mkdirs()) { "Не удалось открыть папку загрузок" }
            record(File(directory, "$key.collection.json"), JSONObject()
                .put("card", JSONObject().put("id", card.id).put("type", card.type).put("title", card.title)
                    .put("subtitle", card.subtitle).put("owner", card.owner).put("cover", card.cover))
                .put("tracks", JSONArray(tracks.map { it.json() })))
            val pending = tracks.distinctBy { it.id.substringBefore(':') }
                .filter { it.available && validId(it.id.substringBefore(':')) && file(it.id) == null }
            jobs.enqueue(uid, pending, quality)
            pending.size
        }
        changes.update { it + 1 }
        schedulePending()
        return count
    }

    fun file(id: String): File? =
        id.substringBefore(':').takeIf { it.matches(Regex("[0-9]{1,32}")) }
            ?.let { File(directory, "$it.mp3") }
            ?.takeIf { it.isFile && it.length() > 0 }

    private fun validId(id: String) = id.matches(Regex("[0-9]{1,32}"))

    suspend fun save(track: Track, uid: String, quality: DownloadQuality): Boolean {
        val id = track.id.substringBefore(':')
        require(validId(id)) { "Трек недоступен для скачивания" }
        val pending = withContext(Dispatchers.IO) {
            check(owner == uid) { "Аккаунт изменился" }
            if (file(id) != null) {
                val metadata = File(directory, "$id.track.json")
                if (!metadata.exists()) record(metadata, track.copy(id = id, queueEntryId = "").json())
                false
            } else {
                jobs.enqueue(uid, listOf(track), quality)
                true
            }
        }
        schedulePending()
        return pending
    }

    suspend fun retryFailed(uid: String) {
        withContext(Dispatchers.IO) {
            check(owner == uid) { "Аккаунт изменился" }
            jobs.retryFailed(uid)
        }
        schedulePending()
    }

    suspend fun runPending(network: Network?): DownloadRun = withContext(Dispatchers.IO) {
        runLock.withLock {
            val account = owner ?: return@withLock DownloadRun.AUTH_NEEDED
            if (jobs.pending(account).isEmpty()) return@withLock DownloadRun.DONE
            val token = runCatching { Storage(context).token() }.getOrNull()
                ?.takeIf { it.isNotBlank() } ?: return@withLock DownloadRun.AUTH_NEEDED
            val http = OkHttpClient.Builder().connectTimeout(15, TimeUnit.SECONDS).readTimeout(20, TimeUnit.SECONDS)
                .apply {
                    if (network != null) {
                        socketFactory(network.socketFactory)
                        dns(object : okhttp3.Dns {
                            override fun lookup(hostname: String) = network.getAllByName(hostname).toList()
                        })
                    }
                }.build()
            val api = YandexApi({ token }, http = http)
            try {
                if (api.profile().uid != account || owner != account) return@withLock DownloadRun.AUTH_NEEDED
            } catch (e: ApiError) {
                if (e.code == 401 || e.code == 403) return@withLock DownloadRun.AUTH_NEEDED
                throw e
            }

            directory.listFiles { file -> file.extension == "part" }?.forEach { it.delete() }
            while (owner == account) {
                val work = jobs.next(account, System.currentTimeMillis()) ?: break
                try {
                    download(account, work, api)
                    jobs.finish(account, work.id)
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    if (e is ApiError && e.code == 401) return@withLock DownloadRun.AUTH_NEEDED
                    jobs.fail(account, work, DownloadFailure.from(e), System.currentTimeMillis())
                } finally {
                    if (owner == account) {
                        mutable.value = jobs.pending(account).associateWith { false }
                        changes.update { it + 1 }
                    }
                }
            }
            if (owner != account) DownloadRun.AUTH_NEEDED
            else if (jobs.pending(account).isNotEmpty()) DownloadRun.RETRY
            else DownloadRun.DONE
        }
    }

    private suspend fun download(account: String, work: DownloadWork, api: YandexApi) {
        val id = work.id
        val metadata = File(directory, "$id.track.json")
        if (file(id) != null) {
            if (!metadata.exists()) record(metadata, work.track.json())
            return
        }
        check(directory.isDirectory || directory.mkdirs()) { "Не удалось открыть папку загрузок" }
        val temporary = try {
            File.createTempFile("$id-", ".part", directory)
        } catch (e: IOException) {
            throw DownloadStorageError(e)
        }
        try {
            api.downloadAudio(id, temporary, work.quality)
            val reader = MediaMetadataRetriever()
            val duration = try {
                reader.setDataSource(temporary.absolutePath)
                reader.extractMetadata(MediaMetadataRetriever.METADATA_KEY_DURATION)?.toLongOrNull() ?: 0
            } finally {
                reader.release()
            }
            if (duration <= 0 || duration + maxOf(3000L, work.track.durationMs / 20) < work.track.durationMs)
                throw IllegalArgumentException("Скачан неполный аудиофайл")
            currentCoroutineContext().ensureActive()
            if (owner != account) throw CancellationException("Аккаунт изменился")
            try {
                record(metadata, work.track.json())
                if (!temporary.renameTo(File(directory, "$id.mp3"))) throw IOException()
            } catch (e: IOException) {
                throw DownloadStorageError(e)
            }
        } finally {
            temporary.delete()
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
            changes.update { it + 1 }
        } finally {
            mutable.value = mutable.value - id
        }
    }

    fun uri(id: String): String? = file(id)?.let { Uri.fromFile(it).toString() }

    private companion object {
        const val DOWNLOAD_JOB = 0x1AD001
    }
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
                    val uid = state.profile?.uid ?: return@task
                    val pending = engine.trackDownloads.save(track, uid, state.settings.downloadQuality)
                    engine.notice(if (pending) "Трек в очереди загрузок" else "Трек уже скачан")
                }
            }
        },
    )
}

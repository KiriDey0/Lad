// SPDX-License-Identifier: AGPL-3.0-only
package com.lad.music

import android.app.Application
import android.content.Context
import android.content.Intent
import android.os.SystemClock
import androidx.core.content.ContextCompat
import androidx.media3.common.*
import androidx.media3.exoplayer.ExoPlayer
import kotlinx.coroutines.*
import kotlinx.coroutines.flow.*
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import org.json.*

internal const val PREVIOUS_RESTART_THRESHOLD_MS = 5_000L

internal fun previousPressRestarts(positionMs: Long): Boolean =
    positionMs > PREVIOUS_RESTART_THRESHOLD_MS

class LadApplication : Application() {
    val updates by lazy { AppUpdates(this) }
    val lockArtwork by lazy { LockArtworkRepository(this) }
    lateinit var engine: MusicEngine

    override fun onCreate() {
        super.onCreate()
        engine = MusicEngine(this)
    }
}

data class AuthState(
    val loading: Boolean = false,
    val code: String = "",
    val url: String = "",
    val error: String = "",
)

@androidx.annotation.OptIn(androidx.media3.common.util.UnstableApi::class)
class MusicEngine(
    val context: Context,
    private val streamLoader: (suspend (String) -> String)? = null,
    private val serviceStarter: (() -> Unit)? = null,
) {
    internal var mediaSessionToken: android.media.session.MediaSession.Token? = null
    val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private val storage = Storage(context)
    private var accessToken = ""
    val api = YandexApi({ accessToken })
    val localLibrary = LocalLibrary(context)
    internal val trackDownloads = TrackDownloads(context)
    private val mutableSleepTimer = MutableStateFlow<SleepTimer?>(null)
    internal val sleepTimer = mutableSleepTimer.asStateFlow()

    internal fun startSleepTimer(minutes: Int?) {
        mutableSleepTimer.value = if (minutes == null) SleepTimer.TrackEnd
            else SleepTimer.Deadline(SystemClock.elapsedRealtime() + minutes.coerceIn(1, MAX_TIMER_MINUTES) * 60_000L)
    }

    internal fun adjustSleepTimer(minuteDelta: Int) {
        val active = mutableSleepTimer.value as? SleepTimer.Deadline ?: return
        mutableSleepTimer.value = SleepTimer.Deadline(
            adjustedTimerDeadline(active.timeMs, SystemClock.elapsedRealtime(), minuteDelta),
        )
    }

    internal fun cancelSleepTimer() { mutableSleepTimer.value = null }
    private val localMedia = LocalMediaServer(context, localLibrary)
    private val localPcm = LocalPcmCache(context)
    private suspend fun stationStream(t: Track, host: String): String = withContext(Dispatchers.IO) {
        var stage = "чтение локального файла"
        try {
            val format = localLibrary.format(t.id)
            val uri = localLibrary.uri(t.id)
            stage = "подготовка аудиофайла ($format)"
            val pcm = if (format in setOf("FLAC", "OGG", "OPUS")) localPcm.prepare(uri, t.id) else null
            stage = "открытие локального потока"
            localMedia.url(t.id, host, pcm)
        } catch (error: Exception) {
            throw stationTransferError(stage, error)
        }
    }
    var chooseLocalFolder: (() -> Unit)? = null
    private suspend fun stream(id: String): String {
        val stored = withContext(Dispatchers.IO) {
            if (id.startsWith("local-track-")) localLibrary.uri(id).toString() else trackDownloads.uri(id)
        }
        return stored ?: streamLoader?.invoke(id) ?: api.stream(id, state.value.settings.downloadQuality)
    }
    suspend fun collection(card:Card,page:Int=0):Catalog {
        if(card.id=="local-all-liked") {
            val local=withContext(Dispatchers.IO) {localLibrary.catalog(Card("local-liked","playlist","Мне нравится"))}
            val remote=state.value.profile?.uid?.let {api.liked(it,limit=5000)} ?: Catalog()
            return Catalog("Мне нравится",(remote.tracks+local.tracks).take(5000),total=remote.total+local.total)
        }
        return if(card.isLocal) withContext(Dispatchers.IO) {localLibrary.catalog(card)} else api.collection(card,page)
    }
    suspend fun lyrics(track:Track):Lyrics = if(track.isLocal) withContext(Dispatchers.IO) {localLibrary.lyrics(track.id)} else api.lyrics(track.id)
    suspend fun addLocalFolder(uri:android.net.Uri) { localLibrary.add(uri) }
    fun requestLocalFolder() { chooseLocalFolder?.invoke() ?: notice("Выбор папки пока недоступен") }

    val waveAudio = com.lad.music.wave.WaveAudio()
    val player =
        ExoPlayer.Builder(context, waveAudio.renderers(context)).build().apply {
            setAudioAttributes(
                AudioAttributes.Builder()
                    .setContentType(C.AUDIO_CONTENT_TYPE_MUSIC)
                    .setUsage(C.USAGE_MEDIA)
                    .build(),
                true,
            )
            setHandleAudioBecomingNoisy(true)
        }
    private val audioProfile = com.lad.music.wave.AudioProfileEffect()
    private val mutable = MutableStateFlow(MusicState(settings = storage.settings()))
    val state = mutable.asStateFlow()
    val uiState =
        state
            .map { it.copy(positionMs = 0) }
            .distinctUntilChanged()
            .stateIn(scope, SharingStarted.WhileSubscribed(5000), state.value.copy(positionMs = 0))
    val position =
        state
            .map { it.positionMs }
            .distinctUntilChanged()
            .stateIn(scope, SharingStarted.WhileSubscribed(5000), state.value.positionMs)
    val remoteWave by lazy {
        com.lad.music.wave.RemoteWaveAudio(context, scope, { id -> stream(id) }) {
            val s = state.value
            com.lad.music.wave.RemoteWavePlayback(s.track?.id, s.positionMs, s.playing,
                s.output == "station" && s.connection == "connected" && !s.demo && (s.profile != null || s.track?.isLocal == true))
        }
    }
    private val mutableAuth = MutableStateFlow(AuthState())
    val auth = mutableAuth.asStateFlow()
    private val mutex = Mutex()
    private val volumeMutex = Mutex()
    private val ratingMutex = Mutex()
    private data class TrackMarks(val uid: String, val time: Long, val liked: Set<String>, val disliked: Set<String>)
    private var trackMarks: TrackMarks? = null
    private var station: StationClient? = null
    private var phoneVolumeBeforeCast: Float? = null
    private var authJob: Job? = null
    private var stationBase = 0L
    private var stationAt = 0L
    private var stationPlaying = false
    private var stationDuration = 0L
    private var stationFileEnded = false
    private var stationPauseUntil = 0L
    private var demoAt = 0L
    private var radio: WaveSession? = null
    private val waveRecent = mutableMapOf<Pair<String, String>, MutableList<String>>()
    private var wavePlayback: WavePlayback? = null
    private var audioGeneration = 0L
    private var failedAudioGeneration = -1L
    private var retriedAudio = false
    private var transferringAudio = false
    private val startedWaveSessions = mutableSetOf<String>()
    private var waveCheckpointAt = 0L
    private val pendingQueueWrites = linkedMapOf<String, SavedQueue>()
    private var queueWriteJob: Job? = null
    private val stationContinuity = StationContinuity()
    private var expected = ""
    private var advancing = false
    private var originalQueue: List<Track>? = null
    private val metadata = mutableMapOf<String, Track>()
    private var lastHydrated = ""
    private val audioManager = context.getSystemService(android.media.AudioManager::class.java)

    private fun deviceVolume(): Float =
        audioManager.getStreamVolume(android.media.AudioManager.STREAM_MUSIC).toFloat() /
            audioManager
                .getStreamMaxVolume(android.media.AudioManager.STREAM_MUSIC)
                .coerceAtLeast(1)

    private var operationEpoch = 0L

    private suspend fun <T> playbackLock(block: suspend () -> T): T {
        val epoch = operationEpoch
        return mutex.withLock {
            requireOperation(epoch)
            block()
        }
    }

    private fun requireOperation(epoch: Long) {
        if (epoch != operationEpoch) throw CancellationException("Действие отменено")
    }

    private fun restorePlayback(old: MusicState, epoch: Long, message: String? = null) {
        if (epoch != operationEpoch) return
        update { current ->
            old.copy(
                settings = current.settings,
                volume = current.volume,
                repeat = current.repeat,
                loading = false,
                message = message ?: current.message,
            )
        }
    }

    private fun update(block: (MusicState) -> MusicState) {
        mutable.update { old ->
            val next = block(old)
            if (next.queue === old.queue) next else next.copy(queue = queueEntries(next.queue))
        }
        observeWavePlayback()
    }

    fun notice(message: String) {
        update { it.copy(message = message) }
    }

    fun clearNotice() {
        update { it.copy(message = null) }
    }

    fun task(action: suspend () -> Unit) =
        scope.launch {
            try {
                action()
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                notice(e.message ?: "Не удалось выполнить действие")
            }
        }

    init {
        player.addListener(
            object : Player.Listener {
                override fun onAudioSessionIdChanged(audioSessionId: Int) {
                    audioProfile.attach(audioSessionId)
                    val a = state.value.settings
                    audioProfile.apply(a.audioEnabled, a.audioPreampDb, a.audioBands)
                }
                override fun onEvents(p: Player, events: Player.Events) {
                    if (state.value.output == "phone" && !state.value.demo)
                        update {
                            it.copy(
                                playing = p.isPlaying,
                                loading = p.playbackState == Player.STATE_BUFFERING,
                                durationMs =
                                    p.duration.takeIf { v -> v > 0 } ?: it.track?.durationMs ?: 0,
                                positionMs = p.currentPosition,
                            )
                        }
                }

                override fun onPlaybackStateChanged(value: Int) {
                    if (
                        value == Player.STATE_ENDED &&
                            state.value.output == "phone" &&
                            !state.value.demo
                    ) {
                        val generation = audioGeneration
                        task { advance(1, automatic = true, localGeneration = generation) }
                    }
                }

                override fun onPlayerError(error: PlaybackException) {
                    if (state.value.output != "phone") return
                    val generation = audioGeneration
                    failedAudioGeneration = generation
                    update { it.copy(playing = false, loading = false) }
                    if (!transferringAudio) task { recoverLocalAudio(generation, error) }
                }
            }
        )
        val localQueue = storage.queue("local-device")
        if (localQueue.tracks.isNotEmpty()) update { it.copy(queue = localQueue.tracks, index = localQueue.index, owned = false) }
        task {
            accessToken =
                runCatching { storage.token() }
                    .getOrElse {
                        notice("Не удалось открыть сохранённую сессию. Войди снова.")
                        ""
                    }
            if (accessToken.isNotBlank()) {
                val epoch = operationEpoch
                try {
                    val p = api.profile()
                    requireOperation(epoch)
                    restoreAccountQueue(p, state.value)
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    notice(e.message ?: "Не удалось проверить сессию")
                }
            }
        }
        scope.launch {
            while (isActive) {
                delay(200)
                val timer = mutableSleepTimer.value
                if (timer is SleepTimer.Deadline && SystemClock.elapsedRealtime() >= timer.timeMs) {
                    cancelSleepTimer()
                    task { pause() }
                }
                val s = state.value
                if (s.settings.syncVolume && !s.demo && s.output == "phone") {
                    val v = deviceVolume()
                    if (kotlin.math.abs(s.volume - v) > .001f) update { it.copy(volume = v) }
                }
                if (s.demo && s.playing) {
                    val now = SystemClock.elapsedRealtime()
                    val delta = now - demoAt
                    demoAt = now
                    update {
                        it.copy(positionMs = (it.positionMs + delta).coerceAtMost(it.durationMs))
                    }
                    if (state.value.positionMs >= s.durationMs) task { advance(1, true) }
                } else if (s.output == "phone" && !s.demo && s.track != null && player.currentMediaItem?.mediaId == s.track?.id) {
                    update {
                        it.copy(
                            positionMs = player.currentPosition.coerceAtLeast(0),
                            playing = player.isPlaying,
                        )
                    }
                } else if (s.output == "station" && !s.demo) {
                    val age = SystemClock.elapsedRealtime() - stationAt
                    val position =
                        (stationBase + if (stationPlaying) age.coerceIn(0, 4000) else 0).coerceIn(
                            0,
                            stationDuration.coerceAtLeast(0),
                        )
                    update { it.copy(positionMs = position) }
                    if (
                        age < 2500 &&
                            s.owned &&
                            !s.loading &&
                            (stationFileEnded || (s.playing && s.durationMs > 0 && position >= s.durationMs - 100)) &&
                            !advancing
                    )
                        { stationFileEnded=false; task { advance(1, true) } }
                }
            }
        }
    }

    suspend fun login(token: String) {
        val epoch = ++operationEpoch
        val old = accessToken
        accessToken = token.trim()
        try {
            val profile = api.profile()
            requireOperation(epoch)
            storage.token(accessToken)
            player.pause()
            station?.close()
            station = null
            stationContinuity.reset()
            restoreAccountQueue(profile, MusicState(settings = state.value.settings))
            task { refreshDevices() }
        } catch (e: Exception) {
            if (epoch == operationEpoch) accessToken = old
            throw e
        }
    }

    fun beginLogin() {
        authJob?.cancel()
        authJob =
            scope.launch {
                try {
                    mutableAuth.value = AuthState(loading = true)
                    val code = api.deviceCode()
                    val deadline =
                        SystemClock.elapsedRealtime() + code.optLong("expires_in", 300) * 1000
                    var interval = code.optLong("interval", 5).coerceAtLeast(5)
                    mutableAuth.value =
                        AuthState(
                            code = code.text("user_code"),
                            url =
                                code.text("verification_url").ifBlank {
                                    code.text("verification_uri")
                                },
                        )
                    while (isActive && SystemClock.elapsedRealtime() < deadline) {
                        delay(interval * 1000)
                        try {
                            val result = api.pollCode(code.text("device_code"))
                            val token = result.text("access_token")
                            if (token.isNotBlank()) {
                                login(token)
                                mutableAuth.value = AuthState()
                                return@launch
                            }
                        } catch (e: ApiError) {
                            if (e.message == "slow_down") interval += 5
                            else if (e.message != "authorization_pending") throw e
                        }
                    }
                    mutableAuth.value = mutableAuth.value.copy(error = "Код истёк. Запроси новый.")
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    mutableAuth.value = AuthState(error = e.message ?: "Не удалось начать вход")
                }
            }
    }

    fun cancelLogin() {
        authJob?.cancel()
        mutableAuth.value = AuthState()
    }

    fun logout() {
        trackDownloads.activateAccount(null)
        cancelSleepTimer()
        operationEpoch++
        authJob?.cancel()
        station?.close()
        station = null
        player.stop()
        localMedia.close()
        accessToken = ""
        storage.token("")
        radio = null
        stationContinuity.reset()
        update { MusicState(settings = it.settings) }
        context.stopService(Intent(context, PlaybackService::class.java))
    }

    fun demo() {
        trackDownloads.activateAccount(null)
        operationEpoch++
        player.stop()
        station?.close()
        station = null
        accessToken = ""
        radio = null
        stationContinuity.reset()
        update {
            MusicState(
                profile = Profile("demo", "Режим знакомства", true),
                demo = true,
                queue = demoTracks,
                index = 0,
                source = "Лад Session · пример",
                owned = true,
                durationMs = demoTracks[0].durationMs,
                settings = it.settings,
            )
        }
        demoAt = SystemClock.elapsedRealtime()
    }

    fun settings(value: Settings) {
        if (value.blockExplicit != state.value.settings.blockExplicit) {
            operationEpoch++
            update { it.copy(loading = false) }
        }
        val wasSync = state.value.settings.syncVolume
        storage.settings(value)
        audioProfile.apply(value.audioEnabled, value.audioPreampDb, value.audioBands)
        if (value.syncVolume && !wasSync && state.value.output == "phone" && !state.value.demo)
            update { it.copy(volume = deviceVolume()) }
        player.volume = if (value.syncVolume && !state.value.demo) 1f else state.value.volume
        update { it.copy(settings = value) }
        if (value.blockExplicit && state.value.track?.explicit == true && state.value.owned)
            task { pause() }
    }

    private fun restoreAccountQueue(profile: Profile, base: MusicState) {
        trackDownloads.activateAccount(profile.uid)
        val saved = storage.queue(profile.uid)
        val current = saved.tracks.getOrNull(saved.index)
        val config = saved.wave?.takeIf { current != null }
        radio = config?.let { createWave(profile.uid, it) }
        startedWaveSessions.clear()
        if (config != null) startedWaveSessions.addAll(saved.startedSessions)
        val progress = saved.progress?.takeIf { config != null && current?.waveRef != null }
        wavePlayback = if (current != null && current.waveRef != null && config != null)
            WavePlayback(current, progress) else null
        if (progress?.started == true) current?.waveRef?.let { startedWaveSessions.add(it.session) }
        update {
            base.copy(
                profile = profile,
                queue = saved.tracks,
                index = saved.index,
                owned = config != null,
                source = if (config != null) "Моя волна" else base.source,
                positionMs = (progress?.position ?: 0).coerceAtMost(current?.durationMs ?: 0),
                durationMs = current?.durationMs ?: 0,
            )
        }
    }

    fun persist() {
        val s = state.value
        if (s.demo) return
        val wave = radio?.source?.configuration()?.takeIf { s.owned }
        val progress = s.track?.let { t ->
            wavePlayback?.takeIf { wave != null && it.matches(t) }
                ?.progress(s.positionMs, SystemClock.elapsedRealtime())
        }
        val uid = s.profile?.uid ?: "local-device"
        pendingQueueWrites[uid] = SavedQueue(s.queue, s.index, wave, progress, startedWaveSessions.toSet())
        if (queueWriteJob?.isActive == true) return
        queueWriteJob = scope.launch {
            while (pendingQueueWrites.isNotEmpty()) {
                val writes = pendingQueueWrites.toMap()
                pendingQueueWrites.clear()
                withContext(Dispatchers.IO) {
                    for ((account, saved) in writes) {
                        storage.writeQueue(account, saved)
                        if (account != "local-device" && saved.tracks.any { it.isLocal }) {
                            storage.writeQueue("local-device", SavedQueue(saved.tracks.filter { it.isLocal },
                                saved.tracks.take(saved.index + 1).count { it.isLocal } - 1))
                        }
                    }
                }
            }
        }
    }

    private fun checkpointWave(force: Boolean = false) {
        val s = state.value
        val uid = s.profile?.uid ?: return
        val t = s.track ?: return
        val played = wavePlayback?.takeIf { radio != null && s.owned && it.matches(t) } ?: return
        val now = SystemClock.elapsedRealtime()
        if (force || (s.playing && now - waveCheckpointAt >= 10_000)) {
            waveCheckpointAt = now
            storage.saveWaveProgress(uid, played.progress(s.positionMs, now))
        }
    }

    private fun foreground() {
        serviceStarter?.let {
            it()
            return
        }
        ContextCompat.startForegroundService(context, Intent(context, PlaybackService::class.java))
    }

    private suspend fun checked(track: Track): Track {
        val s = state.value
        val fresh =
            if (track.isLocal) withContext(Dispatchers.IO) {localLibrary.resolve(track.id)}
            else if (!s.demo && s.settings.blockExplicit && withContext(Dispatchers.IO) { trackDownloads.file(track.id) } == null)
                api.tracks(listOf(track.id)).firstOrNull()?.copy(liked = track.liked)
                    ?: throw IllegalStateException("Не удалось проверить маркировку 18+")
            else track
        check(fresh.available) { "Трек недоступен" }
        check(!(s.settings.blockExplicit && fresh.explicit)) {
            "Трек 18+ пропущен: включён фильтр контента"
        }
        return fresh.copy(queueEntryId = track.queueEntryId, waveRef = track.waveRef)
    }

    private suspend fun recoverLocalAudio(generation: Long, error: PlaybackException) {
        val remote = player.currentMediaItem?.localConfiguration?.uri?.scheme == "https"
        val retryable = error.errorCode in setOf(
            PlaybackException.ERROR_CODE_IO_BAD_HTTP_STATUS,
            PlaybackException.ERROR_CODE_IO_NETWORK_CONNECTION_FAILED,
            PlaybackException.ERROR_CODE_IO_NETWORK_CONNECTION_TIMEOUT,
            PlaybackException.ERROR_CODE_IO_FILE_NOT_FOUND,
        )
        var skipUnavailable = false
        if (remote && retryable && !retriedAudio) {
            val recovered = playbackLock {
                val s = state.value
                if (generation != audioGeneration || !s.owned || s.output != "phone") return@playbackLock true
                retriedAudio = true
                try {
                    start(s.index, s.positionMs, preservePlayback = true)
                    return@playbackLock true
                } catch (e: CancellationException) {
                    throw e
                } catch (e: ApiError) {
                    if (e.code == 404 && radio != null) {
                        update { it.copy(queue = it.queue.mapIndexed { i, t ->
                            if (i == it.index) t.copy(available = false) else t
                        }) }
                        skipUnavailable = true
                    }
                } catch (_: Exception) {
                    // A connection failure can affect every track. Keep the queue available for Play.
                }
                false
            }
            if (recovered) return
        }
        if (skipUnavailable) advance(1, failedCurrent = true, localGeneration = generation)
        else if (failedAudioGeneration == audioGeneration)
            notice("Не удалось воспроизвести аудио. Нажми Play, чтобы заново получить ссылку.")
    }

    private suspend fun start(index: Int, position: Long = 0, paused: Boolean = false, preservePlayback: Boolean = false) {
        val epoch = operationEpoch
        val old = state.value
        val t = checked(old.queue.getOrNull(index) ?: throw IllegalArgumentException("Выбери трек"))
        requireOperation(epoch)
        val targetIndex = queueEntryIndex(state.value.queue, t.queueEntryId)
        if (targetIndex < 0) throw CancellationException("Трек удалён из очереди")
        metadata[t.id] = t
        foreground()
        expected = t.id.substringBefore(':')
        stationFileEnded = false
        stationContinuity.reset()
        val previousAudioGeneration = audioGeneration
        val previousAudioFailure = failedAudioGeneration
        audioGeneration++
        failedAudioGeneration = -1
        if (!preservePlayback) retriedAudio = false
        val previousWavePlayback = wavePlayback
        wavePlayback = when {
            radio == null || t.waveRef == null -> null
            preservePlayback && previousWavePlayback?.matches(t) == true -> previousWavePlayback
            else -> WavePlayback(t)
        }
        update {
            it.copy(
                index = targetIndex,
                queue = it.queue.mapIndexed { i, item -> if (i == targetIndex) t else item },
                loading = true,
                externalTrack = null,
                owned = true,
                playing = false,
            )
        }
        try {
            when {
                old.demo -> {
                    demoAt = SystemClock.elapsedRealtime()
                    update {
                        it.copy(
                            playing = !paused,
                            positionMs = position,
                            durationMs = t.durationMs,
                            loading = false,
                        )
                    }
                }
                old.output == "phone" -> {
                    val url = stream(t.id)
                    requireOperation(epoch)
                    player.setMediaItem(
                        MediaItem.Builder()
                            .setUri(url)
                            .setMediaId(t.id)
                            .setMediaMetadata(
                                MediaMetadata.Builder()
                                    .setTitle(t.title)
                                    .setArtist(t.artist)
                                    .setAlbumTitle(t.album)
                                    .setArtworkUri(t.cover?.let(android.net.Uri::parse))
                                    .build()
                            )
                            .build()
                    )
                    player.volume = if (state.value.settings.syncVolume) 1f else state.value.volume
                    player.prepare()
                    player.seekTo(position)
                    player.playWhenReady = !paused
                    update { it.copy(positionMs = position, durationMs = t.durationMs) }
                }
                else -> {
                    val connected = station ?: throw IllegalStateException("Подключи Станцию")
                    val confirmed = if(t.isLocal) connected.playLocal(t,stationStream(t,connected.device.host),position,paused) else connected.play(t, position, paused)
                    requireOperation(epoch)
                    stationState(confirmed)
                    update { it.copy(loading = false) }
                }
            }
            persist()
            scheduleWaveRefill()
        } catch (e: Exception) {
            if (operationEpoch == epoch) {
                wavePlayback = previousWavePlayback
                audioGeneration = previousAudioGeneration
                failedAudioGeneration = previousAudioFailure
            }
            restorePlayback(old, epoch, e.message)
            throw e
        }
    }

    internal suspend fun playDownloaded(tracks: List<Track>, index: Int, title: String) {
        if (state.value.output != "phone") {
            playbackLock {
                station?.close()
                station = null
                val volume = if (state.value.settings.syncVolume) deviceVolume()
                    else phoneVolumeBeforeCast ?: state.value.volume
                update { it.copy(output = "phone", connection = "disconnected", volume = volume) }
            }
        }
        play(tracks, index, title)
    }

    suspend fun play(tracks: List<Track>, index: Int, source: String) = playbackLock {
        val epoch = operationEpoch
        val old = state.value
        val t = tracks.getOrNull(index) ?: throw IllegalArgumentException("В подборке нет треков")
        checked(t)
        requireOperation(epoch)
        check(tracks.size <= 5000) { "Слишком большая очередь" }
        val oldRadio = radio
        radio = null
        stationContinuity.reset()
        originalQueue = null
        update {
            it.copy(queue = tracks, index = index, source = source, owned = true, shuffle = false)
        }
        try {
            start(index)
        } catch (e: Exception) {
            if (operationEpoch == epoch) radio = oldRadio
            restorePlayback(old, epoch, e.message)
            throw e
        }
    }

    suspend fun applyWavePreferences(value: com.lad.music.wave.WavePreferences) = playbackLock {
        val epoch = operationEpoch
        api.saveWaveSettings(value)
        val before = state.value
        val current = before.track
        if (radio != null && before.owned && current != null) {
            val context = newWave(value.selected)
            val tracks = context.fill(
                { listOf(current) }, { WAVE_AHEAD }, before.settings.blockExplicit,
                waveSearchLimit(before.settings.blockExplicit), { operationEpoch == epoch }, startEarly = true,
            )
            requireOperation(epoch)
            check(tracks.isNotEmpty()) {
                "Настройки сохранены. Новых треков пока нет; прежняя очередь сохранена."
            }
            radio = context
            if (wavePlayback?.started == true) context.remember(current.id)
            originalQueue = null
            update {
                it.copy(queue = before.queue.take(before.index + 1) + tracks, shuffle = false)
            }
            persist()
            scheduleWaveRefill()
        }
    }

    suspend fun wave() = playbackLock {
        val epoch = operationEpoch
        if (state.value.demo) {
            update {
                it.copy(queue = demoTracks, index = 0, source = "Моя волна · пример", owned = true)
            }
            start(0)
            return@playbackLock
        }
        val context = newWave()
        val blockExplicit = state.value.settings.blockExplicit
        val tracks = context.fill(
            { emptyList() }, { WAVE_AHEAD + 1 }, blockExplicit,
            waveSearchLimit(blockExplicit), { operationEpoch == epoch }, startEarly = true,
        )
        requireOperation(epoch)
        check(tracks.isNotEmpty()) {
            "Моя волна пока не вернула подходящие треки. Попробуй ещё раз."
        }
        val old = state.value
        val oldRadio = radio
        radio = context
        originalQueue = null
        update {
            it.copy(queue = tracks, index = 0, source = "Моя волна", owned = true, shuffle = false)
        }
        try {
            start(0)
        } catch (e: Exception) {
            if (epoch == operationEpoch) radio = oldRadio
            restorePlayback(old, epoch)
            throw e
        }
    }

    private suspend fun newWave(selected: Map<String, String> = emptyMap()): WaveSession {
        val uid = state.value.profile?.uid ?: error("Войди в аккаунт")
        val (seeds, mode) = api.waveSeeds(selected)
        return createWave(uid, WaveConfig(seeds, mode))
    }

    private fun createWave(uid: String, config: WaveConfig): WaveSession {
        val mode = config.mode
        val recent = waveRecent.getOrPut(uid to mode) { storage.waveRecent(uid, mode) }
        val source = YandexWaveSource(api, config)
        return WaveSession(source::fetch, recent, { storage.saveWaveRecent(uid, mode, it) }, source)
    }

    private fun waveSearchLimit(blockExplicit: Boolean) = if (blockExplicit) 20 else 4

    private fun observeWavePlayback() {
        val context = radio ?: return
        val played = wavePlayback ?: return
        val s = state.value
        val playing = s.owned && s.playing && !s.loading && s.track?.let(played::matches) == true
        if (played.update(playing, SystemClock.elapsedRealtime())) {
            context.remember(played.track.id)
            startWaveSession(played.track)
            sendWaveFeedback("trackStarted", played.track)
            checkpointWave(force = true)
        } else if (playing) {
            checkpointWave()
        }
    }

    private fun startWaveSession(track: Track) {
        val session = track.waveRef?.session ?: return
        if (startedWaveSessions.add(session)) sendWaveFeedback("radioStarted", track)
    }

    private fun endWaveTrack(type: String) {
        val played = wavePlayback ?: return
        val seconds = played.finish(SystemClock.elapsedRealtime(), skipped = type == "skip") ?: return
        startWaveSession(played.track)
        sendWaveFeedback(type, played.track, seconds)
    }

    private fun sendWaveFeedback(type: String, track: Track, seconds: Double? = null) {
        val context = radio ?: return
        val source = context.source ?: return
        if (track.waveRef == null || state.value.demo) return
        source.queueFeedback(type, track, seconds, java.time.OffsetDateTime.now().toString())
        scheduleWaveFeedback(context)
    }

    private fun scheduleWaveFeedback(context: WaveSession) {
        val source = context.source ?: return
        if (!source.hasFeedback() || context.feedbackJob?.isActive == true) return
        val uid = state.value.profile?.uid
        val token = accessToken
        context.feedbackJob = scope.launch {
            delay(200)
            val valid = { uid == state.value.profile?.uid && token == accessToken && !state.value.demo }
            if (!source.flushFeedback(valid) && valid()) notice("Не удалось отправить обратную связь «Моей волне».")
        }
    }

    private fun waveTail(s: MusicState = state.value) = s.queue.drop(s.index.coerceAtLeast(0))

    private fun waveNeeded(s: MusicState = state.value): Int {
        val ahead = waveTail(s).drop(1).count { it.available && !(s.settings.blockExplicit && it.explicit) }
        return (WAVE_AHEAD - ahead).coerceAtLeast(0)
    }

    private suspend fun replenishWave(context: WaveSession, fillPreview: Boolean = false) {
        val epoch = operationEpoch
        val valid = { radio === context && state.value.owned && operationEpoch == epoch }
        repeat(if (fillPreview) 2 else 1) {
            val additions = try {
                context.fill({ waveTail() }, { waveNeeded() }, state.value.settings.blockExplicit, 1, valid,
                    startEarly = true)
            } finally {
                if (valid()) scheduleWaveFeedback(context)
            }
            if (additions.isEmpty() || !valid()) return
            update {
                val trim = (it.queue.size + additions.size - 5000).coerceIn(0, it.index.coerceAtLeast(0))
                it.copy(queue = it.queue.drop(trim) + additions, index = it.index - trim)
            }
            persist()
            if (waveNeeded() == 0) return
        }
    }

    private fun scheduleWaveRefill() {
        val context = radio ?: return
        if (state.value.demo || waveNeeded() == 0 || context.refillJob?.isActive == true) return
        context.refillJob = task { replenishWave(context, fillPreview = true) }
    }

    suspend fun advance(
        direction: Int,
        automatic: Boolean = false,
        coverSelection: Pair<CoverWindow, Int>? = null,
        expectedEntryId: String? = null,
        failedCurrent: Boolean = false,
        localGeneration: Long? = null,
    ) = playbackLock {
        if (localGeneration != null && (localGeneration != audioGeneration || state.value.output != "phone"))
            return@playbackLock
        if (advancing) return@playbackLock
        val epoch = operationEpoch
        advancing = true
        try {
            val s = state.value
            if (expectedEntryId != null && s.track?.queueEntryId != expectedEntryId)
                return@playbackLock
            if (automatic && direction > 0 && mutableSleepTimer.value == SleepTimer.TrackEnd) {
                cancelSleepTimer()
                pause()
                return@playbackLock
            }
            if (
                coverSelection != null &&
                    !acceptsCoverSelection(s, coverSelection.first, coverSelection.second)
            )
                return@playbackLock
            // The first previous press after five seconds restarts the current
            // track; a second press within the first five seconds changes track.
            if (direction < 0 && !automatic && coverSelection == null && previousPressRestarts(s.positionMs)) {
                if (s.demo) demoAt = SystemClock.elapsedRealtime()
                else if (s.output == "station") {
                    station?.command(JSONObject().put("command", "rewind").put("position", 0))
                    stationBase = 0
                    stationAt = SystemClock.elapsedRealtime()
                } else player.seekTo(0)
                update { it.copy(positionMs = 0) }
                return@playbackLock
            }
            if (s.output == "station" && !s.owned) {
                check(!s.settings.blockExplicit) { "Фильтр 18+ включён. Выбери трек через Лад." }
                station?.command(JSONObject().put("command", if (direction > 0) "next" else "prev"))
                return@playbackLock
            }
            val context = radio
            if (!failedCurrent && context != null && !s.demo && (direction > 0 ||
                    nextPlayable(s.queue, s.index, direction, s.repeat, s.settings.blockExplicit) != null)
            ) {
                endWaveTrack(if (automatic) "trackFinished" else "skip")
            }
            var refills = 0
            val refillLimit = waveSearchLimit(s.settings.blockExplicit)
            val tried = mutableSetOf<String>()
            while (true) {
                val current = state.value
                val repeatMode = if (context != null && direction > 0 && current.repeat == 2) 0 else current.repeat
                var candidate =
                    if (automatic && current.repeat == 1) current.index
                    else
                        nextPlayable(
                            current.queue,
                            current.index,
                            direction,
                            repeatMode,
                            current.settings.blockExplicit,
                        )
                val walked = mutableSetOf<Int>()
                while (candidate != null && walked.add(candidate)) {
                    val key = "${candidate}:${state.value.queue[candidate].id}"
                    if (tried.add(key)) {
                        try {
                            start(candidate)
                            return@playbackLock
                        } catch (e: Exception) {
                            if (
                                e !is LocalFileUnavailable && !(e is ApiError && e.code == 404) &&
                                    (!state.value.settings.blockExplicit ||
                                    !e.message.orEmpty().contains("18+"))
                            )
                                throw e
                        }
                    }
                    candidate =
                        nextPlayable(
                            state.value.queue,
                            candidate,
                            direction,
                            repeatMode,
                            current.settings.blockExplicit,
                        )
                }
                if (context != null && !s.demo && direction > 0 && refills < refillLimit) {
                    replenishWave(context)
                    requireOperation(epoch)
                    refills++
                    if (radio !== context || !state.value.owned) return@playbackLock
                    continue
                }
                pause()
                update { it.copy(loading = false) }
                if (context != null && direction > 0)
                    notice(
                        "Моя волна пока не вернула подходящие треки. Нажми «Следующий», чтобы продолжить поиск."
                    )
                return@playbackLock
            }
        } finally {
            advancing = false
        }
    }

    suspend fun jumpEntry(entryId: String) = jump(-1, entryId)

    suspend fun jump(index: Int, entryId: String? = null) = playbackLock {
        var selectedIndex = entryId?.let { queueEntryIndex(state.value.queue, it) } ?: index
        if (selectedIndex !in state.value.queue.indices) return@playbackLock
        val epoch = operationEpoch
        val old = state.value
        if (old.index != selectedIndex && radio != null) endWaveTrack("skip")
        requireOperation(epoch)
        if (entryId != null) selectedIndex = queueEntryIndex(state.value.queue, entryId)
        if (selectedIndex !in state.value.queue.indices) return@playbackLock
        start(selectedIndex)
    }

    suspend fun toggle() {
        if (state.value.playing) pause() else resume()
    }

    suspend fun pause() {
        operationEpoch++
        stationPauseUntil = SystemClock.elapsedRealtime()+3000
        stationFileEnded = false
        update { it.copy(loading = false) }
        val s = state.value
        if (s.output == "station" && !s.demo) station?.command(JSONObject().put("command", "stop"))
        else player.pause()
        update { it.copy(playing = false) }
        stationPlaying = false
        checkpointWave(force = true)
    }

    suspend fun resume() {
        val epoch = operationEpoch
        val s = state.value
        val t = s.track ?: return
        checked(t)
        requireOperation(epoch)
        foreground()
        if (s.demo) {
            demoAt = SystemClock.elapsedRealtime()
            update { it.copy(playing = true) }
        } else if (s.output == "station") {
            if (t.isLocal) { playbackLock { start(s.index, s.positionMs, preservePlayback = true) } } else if (stationContinuity.pending != null) {
                if (radio != null) advance(1) else playbackLock { start(s.index, s.positionMs, preservePlayback = true) }
            } else station?.command(JSONObject().put("command", "play"))
        } else if (player.currentMediaItem?.mediaId != t.id || failedAudioGeneration == audioGeneration) {
            playbackLock { start(s.index, s.positionMs, preservePlayback = true) }
        } else player.play()
    }

    suspend fun seek(position: Long) {
        val s = state.value
        val p = position.coerceIn(0, s.durationMs.coerceAtLeast(0))
        if (s.demo) {
            demoAt = SystemClock.elapsedRealtime()
        } else if (s.output == "station") {
            station?.command(JSONObject().put("command", "rewind").put("position", p / 1000.0))
            stationBase = p
            stationAt = SystemClock.elapsedRealtime()
        } else player.seekTo(p)
        update { it.copy(positionMs = p) }
        checkpointWave(force = true)
    }

    suspend fun volume(value: Float) = volumeMutex.withLock { setVolume(value) }

    suspend fun adjustVolume(delta: Float) =
        volumeMutex.withLock { setVolume(state.value.volume + delta) }

    private suspend fun setVolume(value: Float) {
        val v = value.coerceIn(0f, 1f)
        if (state.value.output == "station" && !state.value.demo)
            station?.command(JSONObject().put("command", "setVolume").put("volume", v))
        else if (state.value.settings.syncVolume && !state.value.demo) {
            val max = audioManager.getStreamMaxVolume(android.media.AudioManager.STREAM_MUSIC)
            audioManager.setStreamVolume(
                android.media.AudioManager.STREAM_MUSIC,
                (v * max).toInt().coerceIn(0, max),
                0,
            )
            player.volume = 1f
        } else player.volume = v
        update {
            it.copy(
                volume =
                    if (it.settings.syncVolume && !it.demo && it.output == "phone") deviceVolume()
                    else v
            )
        }
    }

    fun add(tracks: List<Track>, next: Boolean = false) {
        val s = state.value
        val eligible = tracks.filter { it.available && !(s.settings.blockExplicit && it.explicit) }
        check(eligible.isNotEmpty()) { "Нет доступных треков с учётом фильтра" }
        check(s.queue.size + eligible.size <= 5000) { "Очередь вмещает до 5000 треков" }
        val position = if (next) (s.index + 1).coerceAtLeast(0) else s.queue.size
        val q = insertQueueEntries(s.queue, eligible, position)
        originalQueue = null
        update { it.copy(queue = q, shuffle = false) }
        persist()
        notice(if (next) "Будет играть следующим" else "Добавлено в очередь")
    }

    fun moveEntry(entryId: String, beforeEntryId: String?) {
        val q = state.value.queue
        val from = queueEntryIndex(q, entryId)
        if (from < 0) return
        val rest = q.filter { it.queueEntryId != entryId }
        val to = if (beforeEntryId == null) rest.size else queueEntryIndex(rest, beforeEntryId)
        if (to >= 0 && from != to) move(from, to)
    }

    fun moveEntryBy(entryId: String, delta: Int) {
        val q = state.value.queue
        val from = queueEntryIndex(q, entryId)
        if (from >= 0 && from + delta in q.indices) move(from, from + delta)
    }

    fun removeEntry(entryId: String) {
        val index = queueEntryIndex(state.value.queue, entryId)
        if (index >= 0) remove(index)
    }

    fun move(from: Int, to: Int) {
        val s = state.value
        val moved = moveQueue(s.queue, s.index, from, to)
        originalQueue = null
        update { it.copy(queue = moved.first, index = moved.second, shuffle = false) }
        persist()
    }

    fun remove(index: Int) {
        val s = state.value
        check(index in s.queue.indices)
        check(!(s.owned && s.index == index)) { "Сначала переключи текущий трек" }
        originalQueue = null
        update {
            it.copy(
                queue = it.queue.filterIndexed { i, _ -> i != index },
                index = if (index < s.index) s.index - 1 else if (index == s.index) -1 else s.index,
                shuffle = false,
            )
        }
        persist()
    }

    fun clearQueue() {
        val s = state.value
        val t = s.queue.getOrNull(s.index)
        radio = null
        stationContinuity.reset()
        originalQueue = null
        update {
            it.copy(
                queue = t?.let { listOf(it) } ?: emptyList(),
                index = if (t != null) 0 else -1,
                shuffle = false,
            )
        }
        persist()
    }

    fun repeat() {
        update { it.copy(repeat = (it.repeat + 1) % 3) }
    }

    fun shuffle() {
        val s = state.value
        if (s.shuffle && originalQueue != null) {
            val q = restoreUnshuffledQueue(s.queue, s.index, originalQueue!!)
            update { it.copy(queue = q, shuffle = false) }
            originalQueue = null
        } else {
            originalQueue = s.queue
            val prefix = s.queue.take((s.index + 1).coerceAtLeast(0))
            update {
                it.copy(queue = prefix + s.queue.drop(prefix.size).shuffled(), shuffle = true)
            }
        }
        persist()
    }

    internal suspend fun refreshTrackMarks() = ratingMutex.withLock {
        val s = state.value
        val uid = s.profile?.uid ?: return@withLock
        if (s.demo || s.track == null || s.track?.isLocal == true) return@withLock
        val now = SystemClock.elapsedRealtime()
        val cached = trackMarks?.takeIf { it.uid == uid && now - it.time < 60_000 }
        val marks = cached ?: catalogResult {
            coroutineScope {
                val liked = async { api.ratingIds(uid, false).toSet() }
                val disliked = async { api.ratingIds(uid, true).toSet() }
                TrackMarks(uid, now, liked.await(), disliked.await())
            }
        }.getOrNull() ?: return@withLock
        if (state.value.profile?.uid != uid || state.value.demo) return@withLock
        trackMarks = marks
        fun apply(track: Track): Track {
            val id = track.id.substringBefore(':')
            return if (track.isLocal) track else track.copy(liked = id in marks.liked, disliked = id in marks.disliked)
        }
        update { it.copy(queue = it.queue.map(::apply), externalTrack = it.externalTrack?.let(::apply)) }
    }

    suspend fun like(track: Track) = ratingMutex.withLock {
        val s = state.value
        val uid = s.profile?.uid
        val latest = s.track?.takeIf { it.id == track.id } ?: track
        val id = track.id.substringBefore(':')
        val marks = trackMarks?.takeIf { it.uid == uid && !s.demo && !track.isLocal }
        val liked = !(marks?.let { id in it.liked } ?: latest.liked)
        if (track.isLocal) localLibrary.like(track.id, liked)
        else if (!s.demo) api.like(uid ?: error("Войди в аккаунт"), id, "track", liked)
        if (state.value.profile?.uid != uid || state.value.demo != s.demo) return@withLock
        if (marks != null) trackMarks = marks.copy(
            liked = if (liked) marks.liked + id else marks.liked - id,
            disliked = if (liked) marks.disliked - id else marks.disliked,
        )
        latest.takeIf { s.track?.id == it.id }?.let {
            sendWaveFeedback(if (liked) "like" else "unlike", it)
        }
        updateTrackRating(track.id) { it.copy(liked = liked, disliked = !liked && it.disliked) }
    }

    internal suspend fun dislike(track: Track, disliked: Boolean) {
        if (track.isLocal) return
        val entry = ratingMutex.withLock {
            val s = state.value
            val uid = s.profile?.uid ?: error("Войди в аккаунт")
            val id = track.id.substringBefore(':')
            if (!s.demo) api.dislike(uid, id, disliked)
            if (state.value.profile?.uid != uid || state.value.demo != s.demo) return@withLock null
            val marks = trackMarks?.takeIf { it.uid == uid }
            if (marks != null) trackMarks = marks.copy(
                liked = if (disliked) marks.liked - id else marks.liked,
                disliked = if (disliked) marks.disliked + id else marks.disliked - id,
            )
            updateTrackRating(track.id) { it.copy(disliked = disliked, liked = !disliked && it.liked) }
            s.track?.takeIf { it.id == track.id }?.let {
                val seconds = if (disliked) wavePlayback?.seconds(SystemClock.elapsedRealtime()) ?: 0.0 else null
                sendWaveFeedback(if (disliked) "dislike" else "undislike", it, seconds)
            }
            notice(if (disliked) "Не нравится" else "Дизлайк снят")
            s.track?.queueEntryId?.takeIf { disliked && s.owned && s.track?.id == track.id && it.isNotBlank() }
        }
        if (entry != null) advance(1, expectedEntryId = entry)
    }

    private fun updateTrackRating(id: String, rating: (Track) -> Track) {
        val canonical = id.substringBefore(':')
        fun updateIf(track: Track) = if (track.id.substringBefore(':') == canonical) rating(track) else track
        update { it.copy(queue = it.queue.map(::updateIf), externalTrack = it.externalTrack?.let(::updateIf)) }
        persist()
    }

    private var deviceRefreshGeneration = 0L

    suspend fun refreshDevices() {
        val generation = ++deviceRefreshGeneration
        update { it.copy(devicesLoading = true) }
        try { refreshDevicesAt(generation) }
        finally { if (generation == deviceRefreshGeneration) update { it.copy(devicesLoading = false) } }
    }

    private suspend fun refreshDevicesAt(generation: Long) {
        val epoch = operationEpoch
        val s = state.value
        if (s.demo) {
            update {
                it.copy(
                    devices = listOf(Device("demo-midi", "Станция Миди · пример", "cucumber", ""))
                )
            }
            return
        }
        val owned = api.devices()
        val found = StationDiscovery(context).discover()
        requireOperation(epoch)
        if (generation != deviceRefreshGeneration) return
        val uid = s.profile?.uid.orEmpty()
        update { current ->
            current.copy(
                devices =
                    owned.map { d ->
                        val lan = found[d.id]
                        d.copy(
                            host = lan?.first ?: storage.host(uid, d.id),
                            port = lan?.second ?: d.port,
                            platform = lan?.third?.ifBlank { d.platform } ?: d.platform,
                        )
                    }
            )
        }
    }

    suspend fun transferPhone() = playbackLock {
        val epoch = operationEpoch
        val s = state.value
        if (s.output == "phone") return@playbackLock
        val localVolume =
            if (s.settings.syncVolume && !s.demo) deviceVolume()
            else phoneVolumeBeforeCast ?: s.volume
        val t = s.track
        val position = s.positionMs
        val wasPlaying = s.playing
        if (t == null) {
            station?.close()
            station = null
            update { it.copy(output = "phone", connection = "disconnected", volume = localVolume) }
            return@playbackLock
        }
        checked(t)
        requireOperation(epoch)
        val q = if (s.owned) s.queue else listOf(t)
        val index = if (s.owned) s.index else 0
        update {
            it.copy(output = "phone", queue = q, index = index, owned = true, volume = localVolume)
        }
        transferringAudio = true
        try {
            start(index, position, !wasPlaying, preservePlayback = true)
            if (!s.demo) {
                val generation = audioGeneration
                withTimeout(10_000) {
                    while (failedAudioGeneration != generation &&
                        (player.playbackState != Player.STATE_READY || wasPlaying && !player.isPlaying)
                    ) delay(25)
                }
                check(failedAudioGeneration != generation) { "Не удалось открыть аудио на этом устройстве." }
                requireOperation(epoch)
                if (wasPlaying) station?.stopConfirmed()
            }
            station?.close()
            station = null
            update { it.copy(connection = "disconnected") }
        } catch (e: Exception) {
            player.pause()
            requireOperation(epoch)
            restorePlayback(s, epoch)
            throw e
        } finally {
            transferringAudio = false
        }
    }

    suspend fun transfer(device: Device, manualHost: String = "", allowAmbiguous: Boolean = false) = playbackLock {
        val epoch = operationEpoch
        val s = state.value
        check(!s.devicesLoading || s.demo) { "Дождись обновления списка Станций" }
        requireIdentifiableDevice(device, s.devices, allowAmbiguous)
        val currentDevice = s.devices.find { it.id == device.id }
        check(s.demo || (currentDevice != null && currentDevice.selectionLabel == device.selectionLabel)) {
            "Имя или комната изменились. Выбери Станцию заново."
        }
        if (s.output == "phone") phoneVolumeBeforeCast = s.volume
        if (s.demo) {
            update { it.copy(output = "station", deviceId = device.id, connection = "connected") }
            return@playbackLock
        }
        val t = s.track
        val wasPlaying = s.playing
        if (t != null) checked(t)
        requireOperation(epoch)
        val host = manualHost.ifBlank { device.host }
        check(host.isNotBlank()) { "Укажи локальный IP этой Станции" }
        val selected = device.copy(host = localIp(host))
        val oldStation = station
        lateinit var candidate: StationClient
        candidate =
            StationClient(
                api,
                selected,
                scope,
                { if (station === candidate) stationState(it) },
                { status, message ->
                    if (station === candidate)
                        update { it.copy(connection = status, message = message ?: it.message) }
                },
            )
        var stage = "подключение к Станции"
        var startedCandidate = false
        try {
            candidate.connect()
            requireOperation(epoch)
            val position = if (s.output == "phone" && t != null && player.currentMediaItem?.mediaId == t.id)
                player.currentPosition.coerceAtLeast(0) else state.value.positionMs
            val confirmed = if (t != null) {
                val localUrl = if (t.isLocal) stationStream(t, selected.host) else null
                stage = "запуск трека на Станции"
                startedCandidate = true
                if (localUrl != null) candidate.playLocal(t, localUrl, position, !wasPlaying)
                else candidate.play(t, position, !wasPlaying)
            } else null
            requireOperation(epoch)
            if (oldStation != null && s.output == "station" && oldStation.device.id != selected.id && wasPlaying) {
                stage = "остановка прежней Станции"
                oldStation.stopConfirmed()
                requireOperation(epoch)
            }
            station = candidate
            if (s.output == "phone") player.pause()
            if (t != null) {
                expected = t.id.substringBefore(':')
                stationContinuity.reset()
            }
            update {
                it.copy(
                    output = "station",
                    deviceId = selected.id,
                    devices = it.devices.map { d -> if (d.id == selected.id) selected else d },
                    connection = "connected",
                    loading = false,
                    playing = false,
                )
            }
            if (confirmed != null) stationState(confirmed)
            oldStation?.close()
            update { it.copy(loading = false) }
            storage.host(s.profile?.uid.orEmpty(), selected.id, selected.host)
        } catch (e: Exception) {
            if (startedCandidate) runCatching { candidate.command(JSONObject().put("command", "stop")) }
            candidate.close()
            requireOperation(epoch)
            station = oldStation
            restorePlayback(s, epoch)
            val error = stationTransferError(stage, e)
            if (t?.isLocal == true && stage == "запуск трека на Станции") {
                throw IllegalStateException("${error.message} ${localMedia.diagnostics(t.id)}", error)
            }
            throw error
        }
    }

    private fun stationState(json: JSONObject) {
        val p = json.optJSONObject("playerState") ?: JSONObject()
        val id = p.text("id").substringBefore(':')
        val old = state.value
        if (old.output != "station") return
        if(old.owned && old.track?.isLocal==true && id==expected && old.playing && !json.optBoolean("playing") && p.optDouble("duration")>2 && p.optDouble("progress")>=p.optDouble("duration")-1.5 && SystemClock.elapsedRealtime()>stationPauseUntil)stationFileEnded=true
        val incomingVolume =
            json.optDouble("volume", old.volume.toDouble()).toFloat().coerceIn(0f, 1f)
        val nearEnd =
            old.playing &&
                old.durationMs > 0 &&
                old.positionMs >= old.durationMs - 1500 &&
                SystemClock.elapsedRealtime() - stationAt < 2500
        val report = stationContinuity.classify(id, expected, old.owned, old.loading, nearEnd)
        if (report == StationReport.STARTING) return
        if (
            report == StationReport.CONTINUATION_START || report == StationReport.CONTINUATION_WAIT
        ) {
            update {
                it.copy(
                    volume = incomingVolume,
                    connection = "connected",
                    loading =
                        if (report == StationReport.CONTINUATION_START) true
                        else advancing || it.loading,
                    playing =
                        if (!advancing && !it.loading) json.optBoolean("playing") else it.playing,
                )
            }
            if (report == StationReport.CONTINUATION_START)
                task {
                    // Stop unknown native autoplay while a filtered radio batch is loading.
                    if (state.value.settings.blockExplicit) pause()
                    advance(1, true)
                }
            return
        }
        stationBase = (p.optDouble("progress") * 1000).toLong()
        stationDuration = (p.optDouble("duration") * 1000).toLong()
        stationAt = SystemClock.elapsedRealtime()
        stationPlaying = json.optBoolean("playing")
        val own = old.queue.getOrNull(old.index)?.takeIf { it.id.substringBefore(':') == id }
        val cached = metadata[id] ?: old.queue.find { it.id.substringBefore(':') == id }
        val t =
            own
                ?: cached
                ?: id.takeIf { it.isNotBlank() }
                    ?.let {
                        Track(
                            it,
                            p.text("title", "Музыка на Станции"),
                            listOf(ArtistRef("", p.text("subtitle"))),
                            durationMs = stationDuration,
                            cover = coverUrl(p.optJSONObject("extra")?.text("coverURI").orEmpty()),
                        )
                    }
        val changed = report == StationReport.EXTERNAL
        update {
            it.copy(
                playing = stationPlaying,
                positionMs = stationBase,
                durationMs = stationDuration,
                volume = json.optDouble("volume", it.volume.toDouble()).toFloat().coerceIn(0f, 1f),
                owned = if (changed) false else it.owned,
                externalTrack = if (own == null) t else null,
                connection = "connected",
            )
        }
        if (changed) {
            val wasWave = radio != null
            radio = null
            stationContinuity.reset()
            if (wasWave) persist()
            notice("Музыку переключили вне Лада. Прежняя очередь сохранена.")
        }
        if (t != null && !t.isLocal && cached == null && lastHydrated != id) {
            lastHydrated = id
            task {
                val full = api.tracks(listOf(id)).firstOrNull() ?: return@task
                metadata[id] = full
                if (state.value.externalTrack?.id == id) update { it.copy(externalTrack = full) }
            }
        }
    }

    companion object {
        val demoTracks =
            listOf(
                    "Первый свет",
                    "Тихий город",
                    "Между станциями",
                    "После полуночи",
                    "Ближе к свету",
                    "До следующего утра",
                )
                .mapIndexed { i, title ->
                    Track(
                        "demo-$i",
                        title,
                        listOf(ArtistRef("demo-artist", "Лад Session")),
                        "demo-album",
                        "Тихий город",
                        216000L + i * 9000L,
                        liked = i % 2 == 0,
                    )
                }
        val demoCards =
            listOf("Первый свет", "Тихий город", "После полуночи", "Ближе к свету").mapIndexed {
                i,
                title ->
                Card("demo-$i", "playlist", title, "Лад Session · пример")
            }
    }
}

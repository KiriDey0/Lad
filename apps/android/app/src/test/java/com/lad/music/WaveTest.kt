// SPDX-License-Identifier: AGPL-3.0-only
package com.lad.music

import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.async
import kotlinx.coroutines.runBlocking
import org.junit.Assert.*
import org.junit.Test

class WaveTest {
    private fun t(id: String, explicit: Boolean = false, available: Boolean = true) =
        Track(id, "Track $id", emptyList(), explicit = explicit, available = available)

    private fun session(
        recent: MutableList<String> = mutableListOf(),
        fetch: suspend (List<String>, Boolean) -> List<Track>,
    ) = WaveSession(fetch, recent, {})

    @Test
    fun explicitOnlyBatchesAreExcludedWhileSearchContinues() = runBlocking {
        val queues = mutableListOf<List<String>>()
        val wave = session { queue, block ->
            assertTrue(block)
            queues += queue
            val n = queues.size
            listOf(t("${n * 2}", explicit = n < 3), t("${n * 2 + 1}", explicit = n < 3))
        }
        val tracks = wave.fill({ listOf(t("1")) }, { 2 }, true, 3, { true })
        assertEquals(listOf(listOf("1"), listOf("1", "2", "3"), listOf("1", "2", "3", "4", "5")), queues)
        assertEquals(listOf("6", "7"), tracks.map { it.id })
    }

    @Test
    fun boundedSearchPreservesSessionAndRetryExclusions() = runBlocking {
        var calls = 0
        val queues = mutableListOf<List<String>>()
        val wave = session { queue, _ ->
            queues += queue
            calls++
            listOf(t("$calls", explicit = calls <= 20))
        }
        assertTrue(wave.fill({ emptyList() }, { 1 }, true, 20, { true }).isEmpty())
        assertEquals(20, calls)
        assertEquals("21", wave.fill({ emptyList() }, { 1 }, true, 1, { true }).single().id)
        assertEquals((1..20).map(Int::toString), queues.last())
    }

    @Test
    fun recentWindowExcludesCanonicalDuplicatesAndAllowsOlderTracks() = runBlocking {
        val recent = mutableListOf<String>()
        val wave = session(recent) { queue, _ ->
            assertFalse("1" in queue)
            assertTrue("2" in queue)
            listOf(t("2:4"), t("3"), t("52"), t("53", available = false), t("1"))
        }
        (1..51).forEach { wave.remember(it.toString()) }
        assertEquals((2..51).map(Int::toString), recent)
        val tracks = wave.fill({ emptyList() }, { 2 }, false, 1, { true })
        assertEquals(listOf("52", "1"), tracks.map { it.id })
    }

    @Test
    fun eachTransitionTakesOneTrackFromReserve() = runBlocking {
        var calls = 0
        val wave = session { _, _ ->
            calls++
            (1..8).map { t(it.toString()) }
        }
        val first = wave.fill({ emptyList() }, { WAVE_AHEAD + 1 }, false, 1, { true })
        assertEquals(listOf("1", "2", "3", "4", "5"), first.map { it.id })
        val next = wave.fill({ first.drop(1) }, { 1 }, false, 1, { true })
        assertEquals("6", next.single().id)
        assertEquals(1, calls)
    }

    @Test
    fun availableReserveIsReturnedBeforeRequestingMore() = runBlocking {
        var requests = 0
        val wave = session { _, _ ->
            check(++requests == 1) { "A ready track was stalled by a network request" }
            listOf(t("1"), t("2"))
        }
        wave.fill({ emptyList() }, { 1 }, false, 1, { true })
        val next = wave.fill({ listOf(t("1")) }, { WAVE_AHEAD }, false, 1, { true }, startEarly = true)
        assertEquals("2", next.single().id)
        assertEquals(1, requests)
    }

    @Test
    fun externalChangeWhileFetchingDoesNotAppendLateBatch() = runBlocking {
        val ready = CompletableDeferred<Unit>()
        val release = CompletableDeferred<Unit>()
        var owned = true
        val wave = session { _, _ ->
            ready.complete(Unit)
            release.await()
            listOf(t("3"))
        }
        val job = async { wave.fill({ emptyList() }, { 1 }, false, 1, { owned }) }
        ready.await()
        owned = false
        release.complete(Unit)
        assertTrue(job.await().isEmpty())
    }

    @Test
    fun playbackCountsPlayingTimeAndEndsOnlyOnce() {
        val playback = WavePlayback(t("1"))
        assertTrue(playback.update(true, 1000))
        assertFalse(playback.update(false, 3100))
        assertFalse(playback.update(true, 10_000))
        assertEquals(4.1, playback.finish(12_000)!!, 0.001)
        assertNull(playback.finish(13_000))
    }

    @Test
    fun restoredPlaybackRetainsLogicalStartAndPlayedTime() {
        val track = t("1").copy(waveRef = WaveTrackRef("session", "batch"))
        val before = WavePlayback(track)
        assertTrue(before.update(true, 1000))
        val progress = before.progress(42_000, 31_000)
        val restored = WavePlayback(track, WaveProgress.read(progress.json()))
        assertTrue(restored.matches(track))
        assertFalse(restored.update(true, 60_000))
        assertEquals(42_000L, progress.position)
        assertEquals(35.0, restored.finish(65_000)!!, 0.001)
        assertEquals(progress.playId, restored.progress(47_000, 65_000).playId)
    }

    @Test
    fun allowedTrackInTwentiethBatchStartsWithoutAnotherClick() = runBlocking {
        var calls = 0
        val wave = session { _, _ ->
            calls++
            listOf(t("$calls", explicit = calls < 20))
        }
        assertEquals("20", wave.fill({ emptyList() }, { 1 }, true, 20, { true }).single().id)
        assertEquals(20, calls)
    }

    @Test
    fun cancelledSearchDoesNotMakeAnotherRequest() = runBlocking {
        val wave = session { _, _ -> error("Cancelled search sent an HTTP request") }
        assertTrue(wave.fill({ emptyList() }, { 1 }, true, 20, { false }).isEmpty())
    }

    @Test
    fun disabledFilterRetainsExplicitSongs() = runBlocking {
        val wave = session { _, _ -> listOf(t("1", explicit = true)) }
        assertEquals("1", wave.fill({ emptyList() }, { 1 }, false, 1, { true }).single().id)
    }

    @Test
    fun repeatedNativeContinuationDoesNotReleaseManagedQueue() {
        val continuity = StationContinuity()
        assertEquals(
            StationReport.CONTINUATION_START,
            continuity.classify("native", "2", true, false, true),
        )
        assertEquals(
            StationReport.CONTINUATION_WAIT,
            continuity.classify("native", "2", true, true, false),
        )
        assertEquals(
            StationReport.CONTINUATION_WAIT,
            continuity.classify("native", "2", true, false, false),
        )
        assertEquals("native", continuity.pending)
    }

    @Test
    fun anotherUserChangeWhileWaitingIsExternal() {
        val continuity = StationContinuity()
        continuity.classify("native", "2", true, false, true)
        assertEquals(StationReport.EXTERNAL, continuity.classify("other", "2", true, true, true))
        assertNull(continuity.pending)
    }

    @Test
    fun expectedTrackAfterRetryClearsNativeContinuation() {
        val continuity = StationContinuity()
        continuity.classify("native", "2", true, false, true)
        assertEquals(StationReport.EXPECTED, continuity.classify("3", "3", true, true, false))
        assertNull(continuity.pending)
    }

    @Test
    fun lateOldReportDuringPlayCommandIsNotAnExternalChange() {
        val continuity = StationContinuity()
        assertEquals(StationReport.STARTING, continuity.classify("old", "3", true, true, false))
        assertEquals(StationReport.EXTERNAL, continuity.classify("other", "3", true, false, false))
    }
}

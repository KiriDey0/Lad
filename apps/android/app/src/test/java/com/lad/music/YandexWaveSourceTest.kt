// SPDX-License-Identifier: AGPL-3.0-only
package com.lad.music

import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.async
import kotlinx.coroutines.runBlocking
import java.util.concurrent.TimeUnit
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.*
import org.junit.Before
import org.junit.Test

class YandexWaveSourceTest {
    private lateinit var server: MockWebServer
    private lateinit var api: YandexApi
    private val seeds = listOf("user:onyourwave", "settingDiversity:favorite")

    @Before fun setup() {
        server = MockWebServer()
        server.start()
        api = YandexApi({ "test-token" }, server.url("/").toString().trimEnd('/'))
    }

    @After fun close() { server.shutdown() }

    private fun batch(id: Int, session: String = "") = MockResponse().setBody(
        """{"result":{"radioSessionId":"$session","batchId":"b$id","sequence":[{"track":{"id":$id,"title":"Track","artists":[]}}]}}"""
    )

    @Test fun usesSavedSettingsAndKeepsFavoriteSessionAcrossBatches() = runBlocking {
        server.enqueue(MockResponse().setBody("""{"result":[{
            "settings2":{"diversity":"favorite","moodEnergy":"calm","language":"russian"},
            "station":{"restrictions2":{"diversity":{"possibleValues":[
                {"value":"favorite","serializedSeed":"settingDiversity:favorite"}
            ]}}}
        }]}"""))
        val (selectedSeeds, mode) = api.waveSeeds()
        assertEquals("favorite", mode)
        assertEquals(seeds + listOf("settingMoodEnergy:calm", "settingLanguage:russian"), selectedSeeds)
        assertEquals("/rotor/station/user:onyourwave/info", server.takeRequest().path)

        val source = YandexWaveSource(api, WaveConfig(selectedSeeds, mode))
        server.enqueue(batch(1, "session"))
        val firstTrack = source.fetch(listOf("old"), false).single()
        val first = server.takeRequest()
        val body = JSONObject(first.body.readUtf8())
        assertEquals("/rotor/session/new", first.path)
        assertTrue(body.getBoolean("allowExplicit"))
        assertEquals("settingDiversity:favorite", body.getJSONArray("seeds").getString(1))
        assertEquals("old", body.getJSONArray("queue").getString(0))
        assertNotNull(first.getHeader("X-Yandex-Music-Client"))

        server.enqueue(batch(2))
        source.fetch(listOf("old", "1"), false)
        val next = server.takeRequest()
        assertEquals("/rotor/session/session/tracks", next.path)
        assertEquals("1", JSONObject(next.body.readUtf8()).getJSONArray("queue").getString(1))

        server.enqueue(MockResponse().setBody("""{"result":{}}"""))
        source.queueFeedback("skip", firstTrack, 0.0, "2026-12-06T15:00:00+03:00")
        assertTrue(source.flushFeedback { true })
        val report = server.takeRequest()
        assertEquals("/rotor/session/session/feedback", report.path)
        val feedback = JSONObject(report.body.readUtf8())
        assertEquals("b1", feedback.getString("batchId"))
        val event = feedback.getJSONObject("event")
        assertEquals("skip", event.getString("type"))
        assertEquals(0, event.getLong("totalPlayedSeconds"))
    }

    @Test fun expiredLoginDoesNotFallBackOrKeepRetrying() = runBlocking {
        server.enqueue(MockResponse().setResponseCode(401))
        val source = YandexWaveSource(api, WaveConfig(seeds, "favorite"))
        val failure = runCatching { source.fetch(emptyList(), false) }.exceptionOrNull()
        assertTrue(failure is ApiError && failure.code == 401)
        assertEquals(1, server.requestCount)
    }

    @Test fun explicitFilterChangeCreatesNewSessionWithSameSeeds() = runBlocking {
        val source = YandexWaveSource(api, WaveConfig(seeds, "favorite"))
        server.enqueue(batch(1, "first"))
        source.fetch(emptyList(), false)
        server.takeRequest()
        server.enqueue(batch(2, "filtered"))
        source.fetch(listOf("1"), true)
        val request = server.takeRequest()
        assertEquals("/rotor/session/new", request.path)
        val body = JSONObject(request.body.readUtf8())
        assertFalse(body.getBoolean("allowExplicit"))
        assertEquals("settingDiversity:favorite", body.getJSONArray("seeds").getString(1))
    }

    @Test fun unknownSessionIsRecreatedAndKeepsTrackFromOldBatchAddressable() = runBlocking {
        val source = YandexWaveSource(api, WaveConfig(seeds, "favorite"))
        server.enqueue(batch(1, "expired"))
        val old = source.fetch(emptyList(), true).single()
        server.takeRequest()
        server.enqueue(MockResponse().setBody("""{"result":{"unknownSession":true}}"""))
        assertTrue(source.fetch(listOf("1"), true).isEmpty())
        assertEquals("/rotor/session/expired/tracks", server.takeRequest().path)
        server.enqueue(batch(2, "renewed"))
        source.fetch(listOf("1"), true)
        val request = server.takeRequest()
        assertEquals("/rotor/session/new", request.path)
        assertEquals("1", JSONObject(request.body.readUtf8()).getJSONArray("queue").getString(0))

        server.enqueue(MockResponse().setBody("""{"result":{}}"""))
        source.queueFeedback("trackFinished", old, 3.5, "2026-12-06T15:00:00+03:00")
        assertTrue(source.flushFeedback { true })
        val report = server.takeRequest()
        assertEquals("/rotor/session/expired/feedback", report.path)
        assertEquals("b1", JSONObject(report.body.readUtf8()).getString("batchId"))
    }

    @Test fun refillBundlesPendingFeedbackWithOriginalBatch() = runBlocking {
        val source = YandexWaveSource(api, WaveConfig(seeds, "favorite", "saved-session", false))
        val track = Track("1", "Track", emptyList(), waveRef = WaveTrackRef("saved-session", "original-batch"))
        source.queueFeedback("skip", track, 9.0, "2026-12-06T15:00:00+03:00")
        server.enqueue(batch(2))
        source.fetch(listOf("1"), false)
        val request = server.takeRequest()
        assertEquals("/rotor/session/saved-session/tracks", request.path)
        val sent = JSONObject(request.body.readUtf8()).getJSONArray("feedbacks").getJSONObject(0)
        assertEquals("original-batch", sent.getString("batchId"))
        assertEquals(9, sent.getJSONObject("event").getLong("totalPlayedSeconds"))
        assertFalse(source.hasFeedback())
    }

    @Test fun inFlightFeedbackDoesNotBlockNextBatch() = runBlocking {
        val config = WaveConfig(seeds, "favorite", "saved-session", false)
        val source = YandexWaveSource(api, WaveConfig.read(config.json())!!)
        val track = Track("1", "Track", emptyList(), waveRef = WaveTrackRef("saved-session", "original"))
        source.queueFeedback("like", track, null, "2026-12-06T15:00:00+03:00")
        server.enqueue(MockResponse().setBody("""{"result":{}}""").setBodyDelay(1, TimeUnit.SECONDS))
        server.enqueue(batch(2))

        val pending = async(start = CoroutineStart.UNDISPATCHED) { source.flushFeedback { true } }
        assertEquals("/rotor/session/saved-session/feedback", server.takeRequest(3, TimeUnit.SECONDS)?.path)
        assertEquals("2", source.fetch(listOf("1"), false).single().id)
        assertFalse(pending.isCompleted)
        assertEquals("/rotor/session/saved-session/tracks", server.takeRequest().path)
        assertTrue(pending.await())
    }
}

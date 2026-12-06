// SPDX-License-Identifier: AGPL-3.0-only
package com.lad.music

import android.test.InstrumentationTestCase
import java.io.IOException
import java.util.UUID

class DownloadQueueDeviceTest : InstrumentationTestCase() {
    fun testQueueSurvivesReopeningAndRetriesOnlyItsOwnAccount() {
        val context = instrumentation.targetContext
        val file = "test-downloads-${UUID.randomUUID()}.sqlite"
        val tracks = listOf(Track("101", "First", emptyList()), Track("102", "Second", emptyList()))
        val now = 100_000L
        try {
            DownloadQueue(context, file).use { queue ->
                queue.enqueue("account-a", tracks, DownloadQuality.LOW)
                queue.enqueue("account-b", tracks.take(1), DownloadQuality.HIGH)
                val first = queue.next("account-a", now)!!
                assertEquals("101", first.id)
                queue.fail("account-a", first, DownloadFailure.from(IOException("offline")), now)
                val second = queue.next("account-a", now)!!
                queue.fail("account-a", second, DownloadFailure.from(ApiError(404, "gone")), now)
            }
            DownloadQueue(context, file).use { queue ->
                assertNull(queue.next("account-a", now))
                assertEquals("101", queue.next("account-b", now)!!.id)
                assertEquals(DownloadQuality.HIGH, queue.next("account-b", now)!!.quality)
                assertEquals(1, queue.failedCount("account-a"))
                assertEquals(setOf("101"), queue.pending("account-a"))
                assertEquals(2, queue.errors("account-a").size)
                val retry = queue.next("account-a", now + 15_000)!!
                assertEquals(1, retry.attempts)
                assertEquals(DownloadQuality.LOW, retry.quality)
                queue.finish("account-a", retry.id)
                assertTrue(queue.pending("account-a").isEmpty())
                queue.retryFailed("account-a")
                assertEquals("102", queue.next("account-a", now)!!.id)
                assertEquals("101", queue.next("account-b", now)!!.id)
            }
        } finally {
            context.deleteDatabase(file)
        }
    }

    fun testOfflineDownloadRegistersPersistentNetworkJob() = kotlinx.coroutines.runBlocking {
        val context = instrumentation.targetContext
        val connectivity = context.getSystemService(android.net.ConnectivityManager::class.java)
        if (connectivity.activeNetwork != null) return@runBlocking // Run on a disconnected test emulator.
        val scheduler = context.getSystemService(android.app.job.JobScheduler::class.java)
        val uid = "download-job-test-${UUID.randomUUID()}"
        val id = "918273645"
        val downloads = TrackDownloads(context.applicationContext)
        try {
            downloads.activateAccount(uid)
            assertTrue(downloads.save(Track(id, "Test", emptyList()), uid, DownloadQuality.LOW))
            val job = scheduler.allPendingJobs.single { it.service.className == DownloadJobService::class.java.name }
            assertTrue(job.isPersisted)
            if (android.os.Build.VERSION.SDK_INT >= 28) assertNotNull(job.requiredNetwork)
            DownloadQueue(context).use { queue ->
                assertEquals(id, queue.next(uid, System.currentTimeMillis())!!.id)
            }
        } finally {
            downloads.activateAccount(null)
            DownloadQueue(context).use { it.finish(uid, id) }
        }
    }

    fun testQueuePositionUpdateKeepsSavedCompositionAndMigratesLegacyData() {
        val context = instrumentation.targetContext
        val uid = "queue-test-${UUID.randomUUID()}"
        val tracks = listOf(Track("101", "First", emptyList()), Track("102", "Second", emptyList()))
        val prefs = context.getSharedPreferences("lad", 0)
        val storage = Storage(context)
        try {
            prefs.edit().putString("queue:$uid",
                org.json.JSONObject().put("index", 0).put("tracks", org.json.JSONArray(tracks.map(Track::json))).toString()).commit()
            assertEquals(tracks, storage.queue(uid).tracks)
            storage.writeQueue(uid, SavedQueue(tracks, 0))
            val composition = prefs.getString("queue:$uid", null)
            storage.writeQueue(uid, SavedQueue(tracks, 1))
            assertEquals(composition, prefs.getString("queue:$uid", null))
            assertEquals(1, Storage(context).queue(uid).index)
            assertEquals(tracks, Storage(context).queue(uid).tracks)
        } finally {
            prefs.edit().remove("queue:$uid").remove("queueCursor:$uid").commit()
        }
    }
}

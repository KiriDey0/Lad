// SPDX-License-Identifier: AGPL-3.0-only
package com.lad.music

import android.app.job.JobParameters
import android.app.job.JobService
import android.os.Build
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch

class DownloadJobService : JobService() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private var running: Job? = null

    override fun onStartJob(params: JobParameters): Boolean {
        val downloads = (application as LadApplication).engine.trackDownloads
        val network = if (Build.VERSION.SDK_INT >= 28) params.network else null
        running?.cancel()
        running = scope.launch {
            val result = try {
                downloads.runPending(network)
            } catch (e: CancellationException) {
                throw e
            } catch (_: Exception) {
                DownloadRun.RETRY
            }
            jobFinished(params, result == DownloadRun.RETRY)
            if (result == DownloadRun.DONE) downloads.kick(delayMs = 250)
        }
        return true
    }

    override fun onStopJob(params: JobParameters): Boolean {
        running?.cancel()
        running = null
        return true
    }

    override fun onDestroy() {
        scope.cancel()
        super.onDestroy()
    }
}

// SPDX-License-Identifier: AGPL-3.0-only
package com.lad.music

import android.content.ContentValues
import android.content.Context
import android.database.sqlite.SQLiteDatabase
import android.database.sqlite.SQLiteOpenHelper
import java.io.IOException
import org.json.JSONObject

internal data class DownloadWork(
    val id: String,
    val track: Track,
    val quality: DownloadQuality,
    val attempts: Int,
)

internal class DownloadStorageError(cause: IOException) : IOException(cause)

internal data class DownloadFailure(val message: String, val retry: Boolean) {
    companion object {
        fun from(error: Exception): DownloadFailure = when (error) {
            is ApiError -> when {
                error.code == 429 || error.code >= 500 -> DownloadFailure("Яндекс временно недоступен.", true)
                error.code == 403 || error.code == 404 -> DownloadFailure("Яндекс не разрешил скачать этот трек.", false)
                else -> DownloadFailure("Не удалось скачать трек (HTTP ${error.code}).", false)
            }
            is DownloadStorageError -> DownloadFailure("Не удалось записать аудиофайл. Проверь свободное место.", false)
            is IOException -> DownloadFailure("Соединение прервалось. Загрузка повторится.", true)
            is IllegalArgumentException -> DownloadFailure("Аудиофайл повреждён или недоступен.", false)
            else -> DownloadFailure("Не удалось сохранить аудиофайл.", false)
        }

        fun nextAttempt(attempts: Int, now: Long) =
            now + (15_000L shl attempts.coerceIn(0, 5))
    }
}

internal class DownloadQueue(context: Context, name: String = "download-queue.sqlite") : SQLiteOpenHelper(context, name, null, 1) {
    override fun onCreate(db: SQLiteDatabase) {
        db.execSQL("""
            CREATE TABLE downloads (
                account TEXT NOT NULL, id TEXT NOT NULL, track TEXT NOT NULL, quality TEXT NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0, due INTEGER NOT NULL DEFAULT 0,
                error TEXT, failed INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(account, id)
            )
        """.trimIndent())
    }

    override fun onUpgrade(db: SQLiteDatabase, oldVersion: Int, newVersion: Int) = Unit

    fun enqueue(account: String, tracks: List<Track>, quality: DownloadQuality) {
        val db = writableDatabase
        db.beginTransaction()
        try {
            for (track in tracks) {
                val id = track.id.substringBefore(':')
                val row = ContentValues().apply {
                    put("account", account)
                    put("id", id)
                    put("track", track.copy(id = id, queueEntryId = "").json().toString())
                    put("quality", quality.name)
                }
                db.delete("downloads", "account=? AND id=? AND failed=1", arrayOf(account, id))
                db.insertWithOnConflict("downloads", null, row, SQLiteDatabase.CONFLICT_IGNORE)
            }
            db.setTransactionSuccessful()
        } finally {
            db.endTransaction()
        }
    }

    fun next(account: String, now: Long): DownloadWork? =
        readableDatabase.rawQuery(
            "SELECT id,track,quality,attempts FROM downloads WHERE account=? AND failed=0 AND due<=? ORDER BY due,rowid LIMIT 1",
            arrayOf(account, now.toString()),
        ).use { cursor ->
            if (!cursor.moveToFirst()) null else DownloadWork(
                cursor.getString(0), Track.fromJson(JSONObject(cursor.getString(1))),
                DownloadQuality.valueOf(cursor.getString(2)), cursor.getInt(3),
            )
        }

    fun pending(account: String): Set<String> = readableDatabase.rawQuery(
        "SELECT id FROM downloads WHERE account=? AND failed=0", arrayOf(account),
    ).use { cursor -> buildSet { while (cursor.moveToNext()) add(cursor.getString(0)) } }

    fun errors(account: String): Map<String, String> = readableDatabase.rawQuery(
        "SELECT id,error FROM downloads WHERE account=? AND error IS NOT NULL", arrayOf(account),
    ).use { cursor -> buildMap { while (cursor.moveToNext()) put(cursor.getString(0), cursor.getString(1)) } }

    fun failedCount(account: String): Int = readableDatabase.rawQuery(
        "SELECT COUNT(*) FROM downloads WHERE account=? AND failed=1", arrayOf(account),
    ).use { cursor -> cursor.moveToFirst(); cursor.getInt(0) }

    fun finish(account: String, id: String) {
        writableDatabase.delete("downloads", "account=? AND id=?", arrayOf(account, id))
    }

    fun fail(account: String, work: DownloadWork, failure: DownloadFailure, now: Long) {
        val row = ContentValues().apply {
            put("error", failure.message)
            put("failed", if (failure.retry) 0 else 1)
            put("attempts", work.attempts + 1)
            put("due", if (failure.retry) DownloadFailure.nextAttempt(work.attempts, now) else 0)
        }
        writableDatabase.update("downloads", row, "account=? AND id=?", arrayOf(account, work.id))
    }

    fun retryFailed(account: String) {
        writableDatabase.execSQL("UPDATE downloads SET failed=0,error=NULL,due=0,attempts=0 WHERE account=? AND failed=1",
            arrayOf(account))
    }
}

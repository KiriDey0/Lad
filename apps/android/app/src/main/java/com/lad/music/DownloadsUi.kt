// SPDX-License-Identifier: AGPL-3.0-only
package com.lad.music

import android.text.format.Formatter
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.rememberScrollState
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.*
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Text
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle

@Composable
private fun downloadCatalog(engine: MusicEngine): DownloadCatalog {
    val revision by engine.trackDownloads.revision.collectAsStateWithLifecycle()
    val catalog by produceState(DownloadCatalog(), revision) { value = engine.trackDownloads.catalog() }
    return catalog
}

@OptIn(androidx.compose.material3.ExperimentalMaterial3Api::class)
@Composable
internal fun DownloadSettings(state: MusicState, engine: MusicEngine, open: () -> Unit) {
    val catalog = downloadCatalog(engine)
    val context = LocalContext.current
    Section("Загрузки")
    Label("Занято ${Formatter.formatFileSize(context, catalog.bytes)}", 14, LocalPalette.current.muted)
    Action("Открыть скачанное", Icons.Outlined.Download, tonal = true, modifier = Modifier.fillMaxWidth(), onClick = open)
    Label("Качество звука", 16, weight = FontWeight.Medium)
    Row(Modifier.horizontalScroll(rememberScrollState()), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        DownloadQuality.entries.forEach { quality ->
            ChoiceChip(
                selected = state.settings.downloadQuality == quality,
                onClick = { engine.settings(engine.state.value.settings.copy(downloadQuality = quality)) },
                label = quality.label,
                showCheck = true,
            )
        }
    }
}

@OptIn(androidx.compose.material3.ExperimentalMaterial3Api::class)
@Composable
internal fun DownloadsView(engine: MusicEngine, bottom: Dp, modifier: Modifier) {
    val catalog = downloadCatalog(engine)
    val p = LocalPalette.current
    var tab by rememberSaveable { mutableIntStateOf(0) }
    var selected by rememberSaveable { mutableStateOf<String?>(null) }
    val ready = catalog.tracks.mapTo(HashSet()) { it.id.substringBefore(':') }
    val group = catalog.collections.firstOrNull { it.card.key == selected }
    val tracks = group?.tracks?.filter { it.id.substringBefore(':') in ready } ?: if (tab == 0) catalog.tracks else emptyList()
    val kind = if (tab == 1) "album" else "playlist"
    val cards = if (group == null && tab != 0) catalog.collections.filter { it.card.type == kind } else emptyList()
    val title = group?.card?.title ?: "Скачанное"
    val play: (Int, Boolean) -> Unit = { index, shuffle ->
        engine.task {
            val queue = if (shuffle) tracks.shuffled() else tracks
            engine.playDownloaded(queue, index, title)
        }
    }
    Column(modifier.fillMaxWidth()) {
        if (catalog.pendingCount > 0) Label("В очереди загрузок — ${catalog.pendingCount}", 13, p.muted)
        catalog.lastError?.let { Label(it, 13, p.muted) }
        val uid = engine.state.value.profile?.uid
        if (catalog.failedCount > 0 && uid != null) {
            Action("Повторить загрузки (${catalog.failedCount})", Icons.Outlined.Refresh, tonal = true) {
                engine.task { engine.trackDownloads.retryFailed(uid) }
            }
        }
        if (group != null) {
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                Tool(Icons.Outlined.ChevronLeft, "К скачанному") { selected = null }
                Column(Modifier.weight(1f)) {
                    Label(title, 20, weight = FontWeight.SemiBold)
                    Label("${tracks.size} из ${group.tracks.size} треков скачано", 13, p.muted)
                }
            }
        } else {
            Row(Modifier.horizontalScroll(rememberScrollState()), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                listOf("Все треки", "Альбомы", "Плейлисты").forEachIndexed { index, text ->
                    FilterChip(selected = tab == index, onClick = { tab = index; selected = null }, label = { Text(text) })
                }
            }
        }
        if (tracks.isNotEmpty()) {
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                Action("Играть", modifier = Modifier.weight(1f)) { play(0, false) }
                Tool(Icons.Outlined.Shuffle, "Перемешать") { play(0, true) }
            }
        }
        LazyColumn(contentPadding = PaddingValues(top = 8.dp, bottom = bottom)) {
            if (cards.isEmpty() && tracks.isEmpty()) item { Label("Здесь пока ничего нет", 16, p.muted) }
            itemsIndexed(cards, key = { _, entry -> entry.card.key }) { _, entry ->
                Row(Modifier.fillMaxWidth().clickable { selected = entry.card.key }.padding(vertical = 10.dp),
                    verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                    Artwork(entry.card.cover, entry.card.title, 48.dp)
                    Column(Modifier.weight(1f)) {
                        Label(entry.card.title, 16, weight = FontWeight.Medium, maxLines = 1)
                        Label("${entry.tracks.count { it.id.substringBefore(':') in ready }} из ${entry.tracks.size} треков скачано", 13, p.muted)
                    }
                    androidx.compose.material3.Icon(Icons.Outlined.ChevronRight, null, tint = p.muted)
                }
            }
            itemsIndexed(tracks, key = { index, track -> "${track.id}:$index" }) { index, track ->
                Row(Modifier.fillMaxWidth().clickable { play(index, false) }.padding(vertical = 8.dp),
                    verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                    Artwork(track.cover, track.title, 44.dp)
                    Column(Modifier.weight(1f)) {
                        Label(track.title, 16, weight = FontWeight.Medium, maxLines = 1)
                        Label(track.artist, 13, p.muted, maxLines = 1)
                    }
                    Tool(Icons.Outlined.PlayArrow, "Включить ${track.title}") { play(index, false) }
                }
            }
        }
    }
}

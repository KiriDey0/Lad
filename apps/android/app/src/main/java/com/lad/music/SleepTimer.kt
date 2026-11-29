// SPDX-License-Identifier: AGPL-3.0-only
package com.lad.music

import android.os.SystemClock
import androidx.compose.animation.core.LinearEasing
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.tween
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.composed
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.semantics.*
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.delay
import kotlin.math.*

internal const val MAX_TIMER_MINUTES = 180

internal sealed interface SleepTimer {
    data class Deadline(val timeMs: Long) : SleepTimer
    data object TrackEnd : SleepTimer
}

internal fun timerMinutesAfterDrag(minutes: Float, from: Float, to: Float): Float =
    minutes + ((to - from + 540f) % 360f - 180f) / 6f

internal fun adjustedTimerDeadline(deadlineMs: Long, nowMs: Long, minuteDelta: Int): Long =
    (deadlineMs + minuteDelta * 60_000L).coerceIn(nowMs + 1_000, nowMs + MAX_TIMER_MINUTES * 60_000L)

private fun dialAngle(point: Offset, center: Offset): Float =
    atan2(point.y - center.y, point.x - center.x) * (180f / PI.toFloat()) + 90f

private fun remainingTime(remainingMs: Long): String {
    val seconds = (remainingMs.coerceAtLeast(0) + 999) / 1000
    return "${seconds / 60}:${(seconds % 60).toString().padStart(2, '0')}"
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun SleepTimerSheet(engine: MusicEngine, active: SleepTimer?, dismiss: () -> Unit) {
    val palette = LocalPalette.current
    var minutes by remember { mutableIntStateOf(30) }
    var endOfTrack by remember { mutableStateOf(false) }

    ModalBottomSheet(
        onDismissRequest = dismiss,
        sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true),
        containerColor = palette.surface,
        contentColor = palette.text,
    ) {
        Column(
            Modifier.fillMaxWidth().padding(horizontal = 24.dp).padding(bottom = 24.dp),
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.spacedBy(16.dp),
        ) {
            Label("Таймер сна", 22, weight = FontWeight.SemiBold)
            when (active) {
                null -> {
                    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                        Label("До конца трека", 15, modifier = Modifier.weight(1f))
                        Switch(endOfTrack, { endOfTrack = it }, modifier = Modifier.semantics {
                            contentDescription = "До конца трека"
                        })
                    }
                    if (!endOfTrack) TimerDial(minutes) { minutes = it }
                    Button(
                        onClick = { engine.startSleepTimer(if (endOfTrack) null else minutes) },
                        modifier = Modifier.fillMaxWidth(),
                        colors = ButtonDefaults.buttonColors(containerColor = palette.accent, contentColor = palette.bg),
                    ) { Text("Запустить") }
                }
                else -> {
                    when (active) {
                        is SleepTimer.Deadline -> {
                            Label("Осталось", 15, palette.muted)
                            RunningTimer(active, engine::adjustSleepTimer)
                        }
                        SleepTimer.TrackEnd -> Label("До конца трека", 18, palette.muted)
                    }
                    OutlinedButton(
                        onClick = { engine.cancelSleepTimer(); dismiss() },
                        modifier = Modifier.fillMaxWidth(),
                    ) { Text("Отменить таймер") }
                }
            }
        }
    }
}

@Composable
private fun RunningTimer(active: SleepTimer.Deadline, adjust: (Int) -> Unit) {
    var now by remember { mutableLongStateOf(SystemClock.elapsedRealtime()) }
    LaunchedEffect(Unit) {
        while (true) {
            now = SystemClock.elapsedRealtime()
            delay(150)
        }
    }
    val remaining = (active.timeMs - now).coerceAtLeast(0)
    val animatedMinutes by animateFloatAsState(
        (remaining - 150).coerceAtLeast(0) / 60_000f,
        tween(durationMillis = 150, easing = LinearEasing),
        label = "Дуга обратного отсчёта",
    )
    TimerFace(
        { animatedMinutes },
        remainingTime(remaining),
        "мин : сек",
        Modifier.semantics {
            contentDescription = "Обратный отсчёт таймера сна"
            customActions = listOf(
                CustomAccessibilityAction("Добавить минуту") { adjust(1); true },
                CustomAccessibilityAction("Убрать минуту") { adjust(-1); true },
            )
        }.timerDrag(initial = { 0f }, range = -MAX_TIMER_MINUTES.toFloat()..MAX_TIMER_MINUTES.toFloat()) { previous, next ->
            adjust(next - previous)
        },
    )
}

@Composable
private fun TimerDial(minutes: Int, change: (Int) -> Unit) {
    TimerFace(
        { minutes.toFloat() }, "$minutes:00", "мин : сек",
        Modifier.semantics {
            contentDescription = "Длительность таймера в минутах"
            progressBarRangeInfo = ProgressBarRangeInfo(minutes.toFloat(), 1f..MAX_TIMER_MINUTES.toFloat(), MAX_TIMER_MINUTES - 2)
            setProgress { change(it.roundToInt().coerceIn(1, MAX_TIMER_MINUTES)); true }
        }.timerDrag(initial = { minutes.toFloat() }, range = 1f..MAX_TIMER_MINUTES.toFloat()) { _, next ->
            change(next)
        },
    )
}

private fun Modifier.timerDrag(
    initial: () -> Float,
    range: ClosedFloatingPointRange<Float>,
    change: (previous: Int, next: Int) -> Unit,
) = composed {
    val currentInitial by rememberUpdatedState(initial)
    val currentChange by rememberUpdatedState(change)
    pointerInput(range.start, range.endInclusive) {
        awaitEachGesture {
            val down = awaitFirstDown()
            val center = Offset(size.width / 2f, size.height / 2f)
            if ((down.position - center).getDistance() < minOf(size.width, size.height) * .29f) return@awaitEachGesture
            down.consume()
            var angle = dialAngle(down.position, center)
            var value = currentInitial()
            var previous = value.roundToInt()
            while (true) {
                val event = awaitPointerEvent()
                val pointer = event.changes.firstOrNull { it.id == down.id } ?: break
                val nextAngle = dialAngle(pointer.position, center)
                value = timerMinutesAfterDrag(value, angle, nextAngle).coerceIn(range)
                val next = value.roundToInt()
                if (next != previous) currentChange(previous, next)
                previous = next
                angle = nextAngle
                pointer.consume()
                if (!pointer.pressed) break
            }
        }
    }
}

@Composable
private fun TimerFace(progress: () -> Float, time: String, unit: String, modifier: Modifier) {
    val p = LocalPalette.current
    Box(Modifier.size(250.dp).then(modifier), contentAlignment = Alignment.Center) {
        Canvas(Modifier.fillMaxSize()) {
            val stroke = 5.dp.toPx()
            val radius = size.minDimension / 2 - 18.dp.toPx()
            val ringGap = 9.dp.toPx()
            fun point(angle: Float, distance: Float): Offset {
                val radians = angle * PI.toFloat() / 180f
                return center + Offset(sin(radians) * distance, -cos(radians) * distance)
            }
            drawCircle(p.raised, radius, style = Stroke(stroke))
            val minutes = progress().coerceIn(0f, MAX_TIMER_MINUTES.toFloat())
            val activeRing = ((ceil(minutes / 60).toInt()) - 1).coerceAtLeast(0)
            for (ring in 0..activeRing) {
                val distance = radius - ring * ringGap
                val sweep = (minutes - ring * 60).coerceIn(0f, 60f) * 6f
                drawArc(p.accent, -90f, sweep, false,
                    topLeft = center - Offset(distance, distance), size = Size(2 * distance, 2 * distance),
                    style = Stroke(if (ring == 0) stroke else stroke * .65f, cap = StrokeCap.Round))
                if (ring == activeRing) drawCircle(p.accent, 8.dp.toPx(), point(sweep, distance))
            }
        }
        Column(horizontalAlignment = Alignment.CenterHorizontally) {
            Label(time, 38, weight = FontWeight.SemiBold)
            Label(unit, 12, p.muted)
        }
    }
}

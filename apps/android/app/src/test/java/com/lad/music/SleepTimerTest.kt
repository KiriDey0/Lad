// SPDX-License-Identifier: AGPL-3.0-only
package com.lad.music

import org.junit.Assert.assertEquals
import org.junit.Test

class SleepTimerTest {
    @Test fun crossingTwelveContinuesPastAnHourInEitherDirection() {
        assertEquals(60f, timerMinutesAfterDrag(59f, 354f, 0f), 0.001f)
        assertEquals(61f, timerMinutesAfterDrag(60f, 0f, 6f), 0.001f)
        assertEquals(59f, timerMinutesAfterDrag(60f, 0f, 354f), 0.001f)
    }

    @Test fun adjustingRunningTimerKeepsElapsedSeconds() {
        assertEquals(90_000L, adjustedTimerDeadline(30_000, 8_000, 1))
        assertEquals(30_000L, adjustedTimerDeadline(90_000, 8_000, -1))
    }

    @Test fun runningTimerClampsToOneSecondAndThreeHours() {
        assertEquals(10_000L, adjustedTimerDeadline(11_000, 9_000, -1))
        assertEquals(9_000L + MAX_TIMER_MINUTES * 60_000L, adjustedTimerDeadline(10_000, 9_000, 181))
    }
}

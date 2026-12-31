package app.kidsmedia.data

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class PinTest {
    @Test
    fun hashVerifiesOnlyTheSamePin() {
        val stored = Pin.hash("4711", iterations = 1_000)
        assertTrue(Pin.verify("4711", stored))
        assertFalse(Pin.verify("4712", stored))
        assertFalse(stored.contains("4711"))
    }

    @Test
    fun saltMakesHashesDiffer() {
        assertNotEquals(Pin.hash("1234", iterations = 1_000), Pin.hash("1234", iterations = 1_000))
    }

    @Test
    fun rejectsMalformedInput() {
        assertFalse(Pin.verify("1234", null))
        assertFalse(Pin.verify("1234", "garbage"))
        assertFalse(Pin.verify("12a4", Pin.hash("1234", iterations = 1_000)))
        assertFalse(Pin.isValid("123"))
        assertFalse(Pin.isValid("12345"))
    }

    @Test
    fun fiveFailuresLockForAMinute() {
        var lock = PinLock()
        repeat(4) { lock = lock.afterFailure(1_000) }
        assertEquals(PinLock(failures = 4), lock)
        assertEquals(0L, lock.remainingMs(1_000))
        lock = lock.afterFailure(1_000)
        assertEquals(60_000L, lock.remainingMs(1_000))
        assertEquals(1L, lock.remainingMs(60_999))
        assertEquals(0L, lock.remainingMs(61_000))
        // Then five new tries.
        assertEquals(PinLock(failures = 1), lock.afterFailure(61_000))
    }

    @Test
    fun aLockFromBeforeARestartIsOver() {
        val lock = PinLock(lockedUntilMs = 5_000_000)
        assertEquals(0L, lock.remainingMs(20_000)) // the since-boot clock began again
    }
}

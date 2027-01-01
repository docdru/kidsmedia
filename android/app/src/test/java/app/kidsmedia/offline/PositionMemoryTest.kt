package app.kidsmedia.offline

import java.io.File
import java.nio.file.Files
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class PositionMemoryTest {
    private val dir = Files.createTempDirectory("positions").toFile()
    private val file = File(dir, "positions.json")

    @After
    fun tearDown() {
        dir.deleteRecursively()
    }

    @Test
    fun keepsPositionsAcrossAnAppStart() {
        PositionMemory(file).note(1, 42_000, sent = false)
        assertEquals(42_000L, PositionMemory(file).unsent(1))
        assertEquals(42_000L, PositionMemory(file).latest(1))
        assertNull(PositionMemory(file).latest(2))
    }

    @Test
    fun aSentPositionNoLongerOverridesTheServer() {
        val memory = PositionMemory(file)
        memory.note(1, 42_000, sent = false)
        memory.markSent(1, 42_000)
        memory.note(1, 42_000, sent = false) // noted again at the same place, e.g. when the service stops
        assertNull(memory.unsent(1))
        assertEquals(42_000L, memory.latest(1)) // still good for a start without the server
        memory.dropSent()
        assertNull(memory.latest(1))
    }

    @Test
    fun aNewerPositionStaysUnsentWhenAnOlderOneArrives() {
        val memory = PositionMemory(file)
        memory.note(1, 50_000, sent = false)
        memory.markSent(1, 42_000)
        memory.dropSent()
        assertEquals(50_000L, memory.unsent(1))
    }

    @Test
    fun aBrokenFileIsLikeNone() {
        file.writeText("{")
        assertNull(PositionMemory(file).latest(1))
    }
}

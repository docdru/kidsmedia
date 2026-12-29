package app.kidsmedia.ui

import app.kidsmedia.data.Pairing
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Test

@OptIn(ExperimentalCoroutinesApi::class)
class PollingTest {
    private val pairing = MutableStateFlow<Pairing?>(null)
    private var runs = 0

    @Test
    fun `a pairing read after the start loads at once, not a minute later`() = runTest {
        backgroundScope.launch { pollWhilePaired(pairing, 60_000) { runs++ } }
        runCurrent()
        assertEquals(0, runs)

        advanceTimeBy(200)
        pairing.value = Pairing("https://media.example.org", "token")
        runCurrent()
        assertEquals(1, runs)
    }

    @Test
    fun `runs again every period while paired`() = runTest {
        pairing.value = Pairing("https://media.example.org", "token")
        backgroundScope.launch { pollWhilePaired(pairing, 60_000) { runs++ } }
        runCurrent()
        assertEquals(1, runs)

        advanceTimeBy(120_000)
        runCurrent()
        assertEquals(3, runs)
    }

    @Test
    fun `stops when unpaired and starts over with a new pairing`() = runTest {
        pairing.value = Pairing("https://media.example.org", "old")
        backgroundScope.launch { pollWhilePaired(pairing, 60_000) { runs++ } }
        runCurrent()

        pairing.value = null
        advanceTimeBy(180_000)
        runCurrent()
        assertEquals(1, runs)

        pairing.value = Pairing("https://media.example.org", "new")
        runCurrent()
        assertEquals(2, runs)
    }
}

package app.kidsmedia.ui

import app.kidsmedia.data.Pairing
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.collectLatest

/**
 * Run [work] as soon as there is a pairing and then every [periodMs], until cancelled.
 *
 * On a cold start the stored pairing is read from disk after the UI is up, so the first value
 * is null. Waiting for it, instead of skipping that round, keeps Home from staying empty for a
 * whole period. A new pairing starts over at once; without one nothing runs.
 */
internal suspend fun pollWhilePaired(pairing: Flow<Pairing?>, periodMs: Long, work: suspend () -> Unit) {
    pairing.collectLatest { current ->
        if (current == null) return@collectLatest
        while (true) {
            work()
            delay(periodMs)
        }
    }
}

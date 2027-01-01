package app.kidsmedia.playback

import android.net.Uri
import androidx.media3.common.MediaItem
import androidx.media3.common.MediaMetadata
import androidx.media3.common.Player
import app.kidsmedia.data.ApiException
import app.kidsmedia.data.HeartbeatRequest
import app.kidsmedia.data.KidsApi
import app.kidsmedia.data.LibraryGroup
import app.kidsmedia.data.LibraryItem
import app.kidsmedia.data.OfflineEvent
import app.kidsmedia.data.Params
import app.kidsmedia.offline.OfflineStore
import app.kidsmedia.offline.PositionMemory
import app.kidsmedia.rules.Decision
import app.kidsmedia.rules.RulesEngine
import java.io.IOException
import java.time.OffsetDateTime
import java.util.UUID
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull
import kotlinx.serialization.json.JsonPrimitive

/** Why playback can't start or had to stop: a server reason code plus params (SPEC §3.2). */
data class Block(
    val reason: String,
    val params: Params = emptyMap(),
    // The file played in a grown-up's "allow now" and that is over (SPEC §3.6): say so first.
    val afterBoost: Boolean = false
)

data class NowPlaying(
    val group: LibraryGroup,
    val item: LibraryItem,
    val remainingSeconds: Long?,
    val grace: Boolean,
    // A grown-up's "allow now" covers this file (SPEC §3.6): the pill shows extra time.
    val boosted: Boolean = false
)

/** Provided by [PlaybackService]: a player configured for audio or video buffering. */
interface PlayerHost {
    fun playerFor(video: Boolean): Player
}

/**
 * Coordinates the server rules with the player (SPEC §5.3):
 * every new file goes through `/play/start` (auto-advance included; the player keeps
 * running, muted, during that check so the tablet stays awake with the screen off),
 * heartbeats every 15 s while playing, a local countdown that stops playback even offline, and the
 * reason screen when the server says no.
 *
 * All methods run on the main thread.
 */
class PlaybackController(
    private val api: KidsApi,
    private val scope: CoroutineScope,
    private val clock: () -> Long,
    private val store: OfflineStore? = null,
    private val positions: PositionMemory? = store?.positions
) {
    private val _nowPlaying = MutableStateFlow<NowPlaying?>(null)
    val nowPlaying: StateFlow<NowPlaying?> = _nowPlaying.asStateFlow()

    private val _block = MutableStateFlow<Block?>(null)
    val block: StateFlow<Block?> = _block.asStateFlow()

    private val _offline = MutableStateFlow(false)
    val offline: StateFlow<Boolean> = _offline.asStateFlow()

    private val _player = MutableStateFlow<Player?>(null)
    val player: StateFlow<Player?> = _player.asStateFlow()

    private var host: PlayerHost? = null
    private var group: LibraryGroup? = null
    private var item: LibraryItem? = null
    private var sessionId: String? = null
    private val guard = PlayGuard(clock)
    private var lastBeatAt = 0L
    private var beating = false
    private var forceQueued = false

    // When the server was asked why the file must stop: the countdown stopped it, or the child
    // pressed play on a file whose time ended while it was paused. null = not asked.
    private var stopAskedAt: Long? = null

    // The local explanation shown because the server took too long. Its answer replaces it.
    private var guessedBlock: Block? = null

    // Where the session's file is. Read it with [sessionPosition].
    private var lastPositionMs = 0L

    // True while an auto-advance waits for `/play/start`: the next file runs muted and isn't a session yet.
    private var advancing = false

    // Offline session (M7): rules are evaluated locally and the play is queued for the server.
    private var offlineSession = false
    private var sessionStartedAt: OffsetDateTime? = null
    private var graceUsed = false
    private var graceRuleIds: Set<Int> = emptySet()

    // The last answer said a boost covers the file (SPEC §3.6).
    private var boosted = false

    private val listener =
        object : Player.Listener {
            override fun onIsPlayingChanged(isPlaying: Boolean) {
                if (advancing) return // the muted run between two files belongs to no session
                guard.setPlaying(isPlaying)
                if (isPlaying) scope.launch { beat() } // refresh the deadline on every resume
                publish()
            }

            override fun onMediaItemTransition(mediaItem: MediaItem?, reason: Int) {
                val id = mediaItem?.mediaId?.toIntOrNull() ?: return
                if (id != item?.id &&
                    (
                        reason == Player.MEDIA_ITEM_TRANSITION_REASON_AUTO ||
                            reason == Player.MEDIA_ITEM_TRANSITION_REASON_SEEK
                        )
                ) {
                    val ended = reason == Player.MEDIA_ITEM_TRANSITION_REASON_AUTO
                    scope.launch { advanceTo(id, ended) }
                }
            }
        }

    fun attach(host: PlayerHost) {
        this.host = host
        restorePlayer()
    }

    /**
     * The service is going away and takes the player with it. Android stops it about a minute
     * after the screen goes off on a paused file, while this controller lives on: keep the
     * session and the position, so [attach] can load the file into the next service's player.
     *
     * The service releases the player right after this call, on the same thread. So this is the
     * position where the sound ends, playing or paused, and playing time stops counting here:
     * the listener is gone and would not report it.
     */
    fun detach() {
        val positionMs = sessionPosition()
        item?.let { notePosition(group, it, positionMs) } // the app may end with the service
        _player.value?.removeListener(listener)
        _player.value = null
        guard.setPlaying(false)
        host = null
    }

    /** Load the paused file into a new service's player. It is only prepared once the child presses play. */
    private fun restorePlayer() {
        val g = group ?: return
        val current = item ?: return
        if (sessionId == null) return
        val p = preparePlayer(g) ?: return
        val queue =
            g.items
                .dropWhile { it.id != current.id }
                .filter { !offlineSession || it.id == current.id || store?.localFile(it.id) != null }
        p.setMediaItems(queue.map { mediaItem(g, it) }, 0, lastPositionMs)
    }

    /**
     * The child has read the reason. A file whose time is over is closed with it: Home then shows
     * what is allowed, not a mini player that looks as if it could play (SPEC §8.4). Its
     * position is stored, so the next allowed start continues there.
     */
    fun dismissBlock() {
        _block.value = null
        if (sessionId != null && guard.expired()) stop()
    }

    fun showBlock(block: Block) {
        _block.value = block
    }

    /** Start [index] of [group] and queue the following items. */
    suspend fun play(group: LibraryGroup, index: Int): Boolean {
        val target = group.items.getOrNull(index) ?: return false
        flushAndWait(sessionPosition())
        val answer =
            try {
                api.start(target.id)
            } catch (e: ApiException) {
                _offline.value = false
                _block.value = Block(e.reason, e.params)
                return false
            } catch (e: IOException) {
                _offline.value = true
                return playOffline(group, index, target)
            }
        _offline.value = false
        if (!answer.allowed) {
            _block.value = Block(answer.reason ?: "not_allowed", answer.params)
            return false
        }
        sessionPosition() // read it before the player may be swapped for the other kind
        val p = preparePlayer(group) ?: return false
        endSession()
        this.group = group
        this.item = target
        sessionId = answer.playSessionId
        sessionStartedAt = store?.now() ?: OffsetDateTime.now()
        guard.reset(answer.remainingSeconds, answer.grace.active)
        boosted = answer.boostUntil != null
        lastBeatAt = clock()
        lastPositionMs = startPosition(group, target, answer.positionMs)
        p.setMediaItems(group.items.drop(index).map { mediaItem(group, it) }, 0, lastPositionMs)
        p.prepare()
        p.play()
        publish()
        return true
    }

    fun togglePlay() {
        val p = _player.value ?: return
        if (p.isPlaying) {
            p.pause()
        } else {
            if (guard.expired()) {
                // Starts the wait for [ANSWER_WAIT_MS]; pressing again doesn't start it over.
                stopAskedAt = stopAskedAt ?: clock()
                scope.launch { beat(force = true) }
                return
            }
            val stale = p.playbackState == Player.STATE_IDLE
            resume(p)
            // The rules may have changed during a long pause. Then the stream answers 403, the
            // player never gets to playing, and only this heartbeat can bring the reason.
            if (stale) scope.launch { beat(force = true) }
        }
    }

    /**
     * Play, also from idle: a player restored after the service was stopped, or one whose
     * connection broke for good while paused (tablet asleep), ignores `play()` until prepared.
     */
    private fun resume(p: Player) {
        if (p.playbackState == Player.STATE_IDLE) p.prepare()
        p.play()
    }

    /** Pause for Listen (SPEC §14.3): the voice and media never play at once. */
    fun pause() {
        _player.value?.takeIf { it.isPlaying }?.pause()
    }

    fun seekBy(deltaMs: Long) {
        val p = _player.value ?: return
        seekTo(p.currentPosition + deltaMs)
    }

    /** Jump to an absolute position, e.g. from the seek bar. Grace bookkeeping follows via heartbeats (§3.3a). */
    fun seekTo(positionMs: Long) {
        val p = _player.value ?: return
        val max = p.duration.takeIf { it > 0 } ?: Long.MAX_VALUE
        p.seekTo(positionMs.coerceIn(0L, max))
    }

    fun stop() {
        flushSession(sessionPosition())
        endSession()
        _player.value?.let {
            it.stop()
            it.clearMediaItems() // nothing left for the lock screen's play button to start
        }
        sessionId = null
        stopAskedAt = null
        guessedBlock = null
        forceQueued = false
        _nowPlaying.value = null
    }

    /** Called every second by the service while it runs. */
    fun tick() {
        val p = _player.value ?: return
        if (!advancing && sessionId != null) {
            if (p.isPlaying) sessionPosition()
            if (guard.expired()) {
                enforceTimeUp(p)
            } else {
                stopAskedAt = null
                if (wantsToPlay(p) && clock() - lastBeatAt >= HEARTBEAT_MS) scope.launch { beat() }
            }
        }
        publish()
    }

    /**
     * The file plays or is meant to: also while it buffers, or after the stream was refused (403).
     * Such a player isn't playing, but only a heartbeat or the countdown can bring the reason.
     */
    private fun wantsToPlay(p: Player): Boolean = p.playWhenReady && p.playbackState != Player.STATE_ENDED

    /**
     * The countdown is at zero: stop, also when offline (SPEC §4.3), and ask the server why. The
     * child must never be left on a stopped player without a word: if no answer (or no usable
     * one) is there after [ANSWER_WAIT_MS], the local rules give the reason. That also covers a
     * tablet that fell asleep during the request and a service that was stopped meanwhile.
     * A file the child paused before is left alone: the next press on play asks, with the same wait.
     */
    private fun enforceTimeUp(p: Player) {
        if (wantsToPlay(p)) {
            p.pause()
            stopAskedAt = clock()
            scope.launch { beat(force = true) }
            return
        }
        val askedAt = stopAskedAt ?: return
        val current = item ?: return
        if (_block.value == null && clock() - askedAt >= ANSWER_WAIT_MS) {
            guessedBlock = offlineStop(current)
            _block.value = guessedBlock
        }
    }

    /** The reason the running file had to stop, or the next one may not follow. */
    private fun stopBlock(reason: String?, params: Params = emptyMap()) =
        Block(reason ?: "not_allowed", params, afterBoost = boosted)

    /**
     * The queue moved on to [mediaId]; [ended]: the previous item played to its end (an
     * automatic transition).
     *
     * The player is not paused while `/play/start` is asked: a paused player gives up its
     * wake and Wi-Fi locks and the service leaves the foreground, so with the screen off the
     * tablet fell asleep in the middle of the request and the next song never started.
     * Instead the next file runs muted and is rewound once the server allows it, or paused
     * when it doesn't (SPEC §4.3, §5.3).
     */
    private suspend fun advanceTo(mediaId: Int, ended: Boolean) {
        val g = group ?: return
        val next = g.items.firstOrNull { it.id == mediaId } ?: return
        val p = _player.value ?: return
        if (advancing) return // a skip during the check: the loop below follows the player
        val volume = p.volume
        advancing = true
        p.volume = 0f
        guard.setPlaying(false) // the muted run counts for no session
        var started = false
        val previous = item
        try {
            if (ended && previous != null) lastPositionMs = (previous.durationS * 1000).toLong()
            flushAndWait(lastPositionMs)
            var target = next
            while (true) {
                val positionMs = startNext(g, target) ?: break
                // Skipped on during the check? Then ask again for the file the player is on now.
                val current = p.currentMediaItem?.mediaId?.toIntOrNull() ?: target.id
                if (current == target.id) {
                    started = true
                    p.seekTo(positionMs) // rewind the muted run to where the file should start
                    p.play()
                    break
                }
                target = g.items.firstOrNull { it.id == current } ?: break
            }
        } finally {
            if (!started) {
                p.pause()
                // Back to the session's file: the player must not stand on a file that may not
                // play. One that was skipped keeps its place, a finished one starts over.
                if (ended && item?.id == previous?.id) lastPositionMs = 0
                val index = (0 until p.mediaItemCount).firstOrNull { isSessionFile(p.getMediaItemAt(it)) }
                if (index != null) p.seekTo(index, lastPositionMs) else p.seekTo(0)
            }
            p.volume = volume
            advancing = false
            guard.setPlaying(p.isPlaying)
            publish()
        }
    }

    /** `/play/start` for the next queue item, or the local rules when offline. null: denied, with the reason shown. */
    private suspend fun startNext(g: LibraryGroup, next: LibraryItem): Long? {
        val answer =
            try {
                api.start(next.id)
            } catch (e: ApiException) {
                _block.value = Block(e.reason, e.params)
                return null
            } catch (e: IOException) {
                _offline.value = true
                return if (advanceOffline(g, next)) lastPositionMs else null
            }
        if (!answer.allowed) {
            _block.value = stopBlock(answer.reason, answer.params)
            return null
        }
        endSession()
        item = next
        sessionId = answer.playSessionId
        sessionStartedAt = store?.now() ?: OffsetDateTime.now()
        guard.reset(answer.remainingSeconds, answer.grace.active)
        boosted = answer.boostUntil != null
        lastBeatAt = clock()
        lastPositionMs = startPosition(g, next, answer.positionMs)
        return lastPositionMs
    }

    private suspend fun beat(force: Boolean = false) {
        if (beating) {
            // A forced beat (the countdown hit zero) must not get lost behind one in flight,
            // or the player stays paused without a reason screen (review finding #7).
            if (force) forceQueued = true
            return
        }
        val p = _player.value ?: return
        val current = item ?: return
        val session = sessionId ?: return
        if (!force && !wantsToPlay(p)) return
        if (offlineSession) {
            localBeat(p, current, force)
            return
        }
        beating = true
        lastBeatAt = clock()
        val playWanted = p.playWhenReady
        val positionMs = sessionPosition()
        // Unsent until the answer is here: a newer position noted in the meantime then stays.
        val noted = notePosition(group, current, positionMs)
        // After a forced beat: play on, unless the child pressed pause while it was in flight.
        val playOn = {
            val pausedMeanwhile = playWanted && !p.playWhenReady
            if (force && !p.isPlaying && !pausedMeanwhile && _block.value == null) resume(p)
        }
        try {
            val answer =
                api.heartbeat(
                    HeartbeatRequest(
                        current.id,
                        session,
                        guard.playedSecondsTotal(),
                        positionMs
                    )
                )
            if (noted != null) positions?.markSent(current.id, noted)
            _offline.value = false
            if (sessionId != session) return // closed or replaced while the answer was on its way
            if (!answer.allowed) {
                p.pause()
                guard.update(0, false)
                _block.value = stopBlock(answer.reason, answer.params)
            } else {
                guard.update(answer.remainingSeconds, answer.grace.active)
                boosted = answer.boostUntil != null
                dropGuess()
                playOn()
            }
        } catch (e: ApiException) {
            if (sessionId != session) return
            if (e.status == 404 && e.reason == "unknown_session") {
                if (restartSession(current)) {
                    dropGuess()
                    playOn()
                }
            } else if (guard.expired()) {
                _block.value = offlineStop(current) // an error says nothing about the rules
            }
        } catch (e: IOException) {
            _offline.value = true
            if (sessionId == session && guard.expired()) _block.value = offlineStop(current) // offline and out of time
        } finally {
            beating = false
            publish()
            if (forceQueued) {
                forceQueued = false
                scope.launch { beat(force = true) }
            }
        }
    }

    /** The server allows the file after all (grace, or more time): the local explanation goes. */
    private fun dropGuess() {
        if (guessedBlock != null && _block.value === guessedBlock) _block.value = null
        guessedBlock = null
    }

    /**
     * SPEC §3.3: the last heartbeat of an online session before it's replaced or stopped,
     * so the playing time since the previous heartbeat (up to 15 s per file) is counted.
     * The answer is ignored: it's about the file that is ending, and the next file gets
     * its own `/play/start`. Values are captured now, before the session is replaced.
     */
    private fun flushSession(positionMs: Long): Job? {
        if (offlineSession) return null
        val current = item ?: return null
        val session = sessionId ?: return null
        val request = HeartbeatRequest(current.id, session, guard.playedSecondsTotal(), positionMs)
        val noted = notePosition(group, current, positionMs)
        return scope.launch {
            try {
                api.heartbeat(request)
                if (noted != null) positions?.markSent(current.id, noted)
            } catch (ignored: IOException) {
                // Best effort: if it doesn't arrive, these few seconds stay uncounted. The
                // position is noted on the tablet.
            }
        }
    }

    /** Flush before the next `/play/start`, so its minute check sees the time just played. */
    private suspend fun flushAndWait(positionMs: Long) {
        val job = flushSession(positionMs) ?: return
        withTimeoutOrNull(FLUSH_TIMEOUT_MS) { job.join() }
    }

    /** SPEC §3.3: an unknown or pruned session -> start again (re-evaluates the rules). true: allowed. */
    private suspend fun restartSession(current: LibraryItem): Boolean {
        val p = _player.value ?: return false
        val answer =
            try {
                api.start(current.id)
            } catch (e: IOException) {
                return false
            }
        if (!answer.allowed) {
            p.pause()
            _block.value = stopBlock(answer.reason, answer.params)
            return false
        }
        sessionId = answer.playSessionId
        guard.reset(answer.remainingSeconds, answer.grace.active)
        boosted = answer.boostUntil != null
        return true
    }

    private fun preparePlayer(group: LibraryGroup): Player? {
        val p = host?.playerFor(group.isVideo) ?: return null
        if (_player.value !== p) {
            _player.value?.removeListener(listener)
            p.addListener(listener)
            _player.value = p
        }
        return p
    }

    /** No server: play the downloaded copy if the local rules engine allows it (M7). */
    private fun playOffline(group: LibraryGroup, index: Int, target: LibraryItem): Boolean {
        val store = this.store
        if (store == null || store.localFile(target.id) == null) {
            _block.value = Block("offline")
            return false
        }
        val decision = store.decide(group.id, target.id)
        if (decision == null) {
            _block.value = Block("offline")
            return false
        }
        if (!decision.allowed) {
            _block.value = Block(decision.reason?.wire ?: "not_allowed", paramsOf(decision.params))
            return false
        }
        sessionPosition() // read it before the player may be swapped for the other kind
        val p = preparePlayer(group) ?: return false
        endSession()
        this.group = group
        this.item = target
        lastPositionMs = startPosition(group, target, null)
        startOfflineSession(decision)
        // Only downloaded items are queued: the rest can't play without a connection.
        val queue = group.items.drop(index).filter { store.localFile(it.id) != null }
        p.setMediaItems(queue.map { mediaItem(group, it) }, 0, lastPositionMs)
        p.prepare()
        p.play()
        publish()
        return true
    }

    private fun advanceOffline(group: LibraryGroup, next: LibraryItem): Boolean {
        val decision = store?.takeIf { it.localFile(next.id) != null }?.decide(group.id, next.id)
        if (decision == null || !decision.allowed) {
            _block.value =
                stopBlock(decision?.reason?.wire ?: "offline", decision?.let { paramsOf(it.params) } ?: emptyMap())
            return false
        }
        endSession()
        item = next
        lastPositionMs = startPosition(group, next, null)
        startOfflineSession(decision)
        return true
    }

    private fun startOfflineSession(decision: Decision) {
        offlineSession = true
        graceUsed = false
        graceRuleIds = emptySet()
        sessionId = "offline-${UUID.randomUUID()}"
        sessionStartedAt = store?.now() ?: OffsetDateTime.now()
        guard.reset(decision.remainingSeconds?.toInt(), false)
        boosted = decision.boostUntil != null
        lastBeatAt = clock()
    }

    /**
     * The heartbeat's job offline: re-evaluate locally, with grace (§3.3a) once per session.
     * A running grace covers only the rules that granted it; a rule that expires later
     * must grant its own grace (RulesEngine.extendGrace, like the server).
     */
    private fun localBeat(p: Player, current: LibraryItem, force: Boolean) {
        lastBeatAt = clock()
        val g = group ?: return
        val positionMs = sessionPosition()
        notePosition(g, current, positionMs)
        val decision = store?.decide(g.id, current.id, guard.playedSecondsTotal(), sessionStartedAt) ?: return
        val itemLeft = (current.durationS - positionMs / 1000.0).coerceAtLeast(0.0)
        when {
            decision.allowed -> {
                boosted = decision.boostUntil != null
                if (!guard.graceActive) guard.update(decision.remainingSeconds?.toInt(), false)
                if (force && !p.isPlaying && _block.value == null) resume(p)
            }
            guard.graceActive && !guard.expired() -> {
                val extended = RulesEngine.extendGrace(decision, itemLeft, graceRuleIds)
                val added = decision.denials.filter { it.ruleId !in graceRuleIds }
                if (extended == null) {
                    stopLocally(p, decision)
                } else if (added.isNotEmpty()) {
                    graceRuleIds = extended
                    val cap = added.minOf { it.graceMinutes } * 120L // 2 x grace_minutes
                    guard.update(minOf(guard.remainingSeconds() ?: cap, cap).toInt(), true)
                }
            }
            else -> {
                val grace = if (graceUsed) null else RulesEngine.graceRule(decision, itemLeft)
                if (grace != null) {
                    graceUsed = true
                    graceRuleIds = decision.denials.map { it.ruleId }.toSet()
                    guard.update(minOf(itemLeft, grace.graceMinutes * 120.0).toInt() + 1, true)
                } else {
                    stopLocally(p, decision)
                }
            }
        }
        publish()
    }

    /**
     * The countdown ran out while the server can't be reached. The server didn't say why,
     * so ask the local rules (the offline snapshot) for the real reason; without one, show
     * a neutral "break" rather than guessing "time's up" (review finding #8).
     */
    private fun offlineStop(current: LibraryItem): Block {
        val g = group
        val decision = g?.let { store?.decide(it.id, current.id, 0.0, sessionStartedAt) }
        val reason = decision?.takeIf { !it.allowed }?.reason
        return if (decision != null && reason != null) {
            stopBlock(reason.wire, paramsOf(decision.params))
        } else {
            stopBlock(PAUSE_REASON)
        }
    }

    private fun stopLocally(p: Player, decision: Decision) {
        p.pause()
        guard.update(0, false)
        graceRuleIds = emptySet()
        _block.value = stopBlock(decision.reason?.wire, paramsOf(decision.params))
    }

    /** Queue the finished offline play for /api/play/batch (online plays count via heartbeats). */
    private fun endSession() {
        val store = this.store
        val current = item
        val g = group
        val started = sessionStartedAt
        if (offlineSession && store != null && current != null && g != null && started != null) {
            val positionMs = sessionPosition()
            notePosition(g, current, positionMs)
            val event =
                OfflineEvent(
                    eventId = UUID.randomUUID().toString(),
                    mediaId = current.id,
                    groupId = g.id,
                    startedAt = started.toString(),
                    seconds = guard.playedSecondsTotal(),
                    positionMs = resumePoint(current, positionMs)
                )
            scope.launch { store.record(event) }
        }
        offlineSession = false
        sessionStartedAt = null
    }

    private fun isSessionFile(media: MediaItem?): Boolean = media != null && media.mediaId == item?.id?.toString()

    /**
     * Where the session's file is, in ms. The player's position only counts while the player is on
     * that file: during an auto-advance, after a denied one or right after the player was swapped
     * it belongs to another file, and storing it would send this one back to the start.
     */
    private fun sessionPosition(): Long {
        val p = _player.value
        if (p != null && !advancing && isSessionFile(p.currentMediaItem)) {
            lastPositionMs = p.currentPosition.coerceAtLeast(0) // the server refuses a negative one
        }
        return lastPositionMs
    }

    /** SPEC §5.3: a file stopped in its last 3 % starts from the beginning next time. */
    private fun resumePoint(item: LibraryItem, positionMs: Long): Long =
        if (positionMs >= item.durationS * 1000 * RESUME_RESET_FRACTION) 0 else positionMs

    /** Remember on the tablet where [item] is (SPEC §5.3). Returns what was noted, null if nothing. */
    private fun notePosition(group: LibraryGroup?, item: LibraryItem, positionMs: Long): Long? {
        if (positions == null || sessionId == null || group?.resumes != true) return null
        return resumePoint(item, positionMs).also { positions.note(item.id, it) }
    }

    /** Where [item] starts. [serverMs]: the server's answer, null when offline. */
    private fun startPosition(group: LibraryGroup, item: LibraryItem, serverMs: Long?): Long = when {
        !group.resumes -> 0
        serverMs != null -> positions?.unsent(item.id) ?: serverMs
        else -> positions?.latest(item.id) ?: item.positionMs
    }

    private fun paramsOf(params: Map<String, Any?>): Params = params.mapValues { (_, v) ->
        when (v) {
            null -> null
            is Number -> JsonPrimitive(v)
            else -> JsonPrimitive(v.toString())
        }
    }

    private fun publish() {
        val g = group
        val i = item
        _nowPlaying.value =
            if (g == null || i == null || sessionId == null) {
                null
            } else {
                NowPlaying(g, i, guard.remainingSeconds(), guard.graceActive, boosted && !guard.graceActive)
            }
    }

    private fun mediaItem(group: LibraryGroup, item: LibraryItem): MediaItem {
        val metadata =
            MediaMetadata
                .Builder()
                .setTitle(item.title)
                .setArtist(group.name)
                .setArtworkUri((item.thumb ?: group.cover)?.let { Uri.parse(api.url(it.url) + "?size=lg") })
                .build()
        return MediaItem
            .Builder()
            .setMediaId(item.id.toString())
            // A downloaded copy is used online too: it saves data, and heartbeats still count.
            .setUri(
                store?.localFile(item.id)?.let { Uri.fromFile(it) }
                    ?: Uri.parse(api.url("/api/media/${item.id}/stream"))
            )
            .setMediaMetadata(metadata)
            .build()
    }

    companion object {
        const val HEARTBEAT_MS = 15_000L
        const val FLUSH_TIMEOUT_MS = 3_000L

        /** How long a stopped file waits for the server's reason before the local one shows. */
        const val ANSWER_WAIT_MS = 5_000L
        private const val RESUME_RESET_FRACTION = 0.97

        /** App-side reason (never from the server): stopped offline for an unknown reason. */
        const val PAUSE_REASON = "pause"
    }
}

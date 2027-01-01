package app.kidsmedia.playback

import android.content.ContextWrapper
import androidx.media3.common.MediaItem
import androidx.media3.common.Player
import app.kidsmedia.data.ApiJson
import app.kidsmedia.data.Credentials
import app.kidsmedia.data.KidsApi
import app.kidsmedia.data.LibraryGroup
import app.kidsmedia.data.LibraryItem
import app.kidsmedia.data.Snapshot
import app.kidsmedia.data.SnapshotRule
import app.kidsmedia.data.SnapshotUsage
import app.kidsmedia.data.buildHttpClient
import app.kidsmedia.offline.OfflineStore
import app.kidsmedia.offline.PositionMemory
import app.kidsmedia.offline.TrustedClock
import java.io.File
import java.lang.reflect.Proxy
import java.nio.file.Files
import java.util.Collections
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

/**
 * Playback with the tablet asleep (SPEC §4.3, §5.3): the player must keep running while
 * `/play/start` is asked for the next file, or the tablet falls asleep in between, and a
 * paused file must continue after Android stopped the service.
 */
class PlaybackControllerTest {
    private val server = MockWebServer()
    private val credentials by lazy { FakeCredentials(server.url("/").toString().trimEnd('/'), "secret-token") }
    private val http by lazy { buildHttpClient(credentials) }
    private val api by lazy { KidsApi(http, credentials) }
    private lateinit var controller: PlaybackController
    private var player = FakePlayer()
    private val dir = Files.createTempDirectory("kidsmedia").toFile()

    private class FakeCredentials(override val baseUrl: String?, override val token: String?) : Credentials

    /** Records what the controller does to the player; everything else answers with a default. */
    private class FakePlayer {
        val calls: MutableList<String> = Collections.synchronizedList(mutableListOf())
        var listener: Player.Listener? = null

        @Volatile var volume = 1f

        @Volatile var playWhenReady = false

        @Volatile var state = Player.STATE_IDLE

        @Volatile var positionMs = 0L
        var items: List<MediaItem> = emptyList()

        @Volatile var index = 0

        val proxy: Player =
            Proxy.newProxyInstance(Player::class.java.classLoader, arrayOf(Player::class.java)) { self, method, raw ->
                val args = raw.orEmpty()
                when (method.name) {
                    "addListener" -> listener = args[0] as Player.Listener
                    "setVolume" -> {
                        volume = args[0] as Float
                        calls += "volume=$volume"
                    }
                    "getVolume" -> return@newProxyInstance volume
                    "play" -> {
                        playWhenReady = true
                        calls += "play"
                    }
                    "pause" -> {
                        playWhenReady = false
                        calls += "pause"
                    }
                    "clearMediaItems" -> {
                        items = emptyList()
                        calls += "clearMediaItems"
                    }
                    "prepare" -> {
                        state = Player.STATE_READY
                        calls += "prepare"
                    }
                    "setMediaItems" -> {
                        items = (args[0] as List<*>).map { it as MediaItem }
                        index = args[1] as Int
                        positionMs = args[2] as Long
                    }
                    "getPlaybackState" -> return@newProxyInstance state
                    "getCurrentPosition" -> return@newProxyInstance positionMs
                    "getCurrentMediaItem" -> return@newProxyInstance items.getOrNull(index)
                    "getMediaItemCount" -> return@newProxyInstance items.size
                    "getMediaItemAt" -> return@newProxyInstance items[args[0] as Int]
                    "getPlayWhenReady" -> return@newProxyInstance playWhenReady
                    "seekTo" -> {
                        if (args.size == 2) index = args[0] as Int
                        positionMs = args.last() as Long
                        calls += "seekTo=${args.last()}"
                    }
                    "isPlaying" -> return@newProxyInstance playWhenReady && state == Player.STATE_READY
                    "equals" -> return@newProxyInstance (self === args[0])
                    "hashCode" -> return@newProxyInstance 1
                    "toString" -> return@newProxyInstance "FakePlayer"
                }
                when (method.returnType) {
                    Boolean::class.javaPrimitiveType -> false
                    Int::class.javaPrimitiveType -> 0
                    Long::class.javaPrimitiveType -> 0L
                    Float::class.javaPrimitiveType -> 0f
                    else -> null
                }
            } as Player
    }

    private val group =
        LibraryGroup(
            id = 1,
            name = "Music",
            kind = "music",
            color = "#4552C7",
            items = listOf(LibraryItem(1, "One", 180.0), LibraryItem(2, "Two", 200.0))
        )

    @Before
    fun setUp() {
        server.start()
        controller = PlaybackController(api, CoroutineScope(Dispatchers.Unconfined), { System.nanoTime() / 1_000_000 })
        controller.attach(host())
    }

    private fun host() = object : PlayerHost {
        override fun playerFor(video: Boolean): Player = player.proxy
    }

    @After
    fun tearDown() {
        server.shutdown()
        dir.deleteRecursively()
    }

    private fun allowed(session: String) =
        MockResponse().setBody("""{"allowed":true,"play_session_id":"$session","position_ms":0}""")

    /** Song one plays; then the player moves on to song two by itself, answered with [next]. */
    private fun playThenAdvance(vararg next: MockResponse) {
        server.enqueue(allowed("s1"))
        next.forEach { server.enqueue(it) }
        runBlocking { assertTrue(controller.play(group, 0)) }
        assertEquals("/api/play/start", server.takeRequest().path)
        player.calls.clear()
        player.items = player.items.drop(1)
        val listener = checkNotNull(player.listener)
        listener.onMediaItemTransition(
            MediaItem.Builder().setMediaId("2").build(),
            Player.MEDIA_ITEM_TRANSITION_REASON_AUTO
        )
    }

    private fun waitFor(what: String, condition: () -> Boolean) {
        val deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(10)
        while (!condition()) {
            assertTrue("timed out waiting for $what, calls: ${player.calls}", System.nanoTime() < deadline)
            Thread.sleep(10)
        }
    }

    @Test
    fun autoAdvanceKeepsThePlayerRunningWhileTheServerIsAsked() {
        // The final heartbeat of song one and the start of song two both take a moment.
        playThenAdvance(
            MockResponse().setBody("""{"allowed":true}""").setBodyDelay(500, TimeUnit.MILLISECONDS),
            allowed("s2").setBodyDelay(500, TimeUnit.MILLISECONDS)
        )

        // While the requests are in flight: muted, but never paused.
        assertEquals("/api/play/heartbeat", server.takeRequest().path)
        assertEquals(listOf("volume=0.0"), player.calls.toList())
        assertTrue(player.playWhenReady)
        assertEquals("/api/play/start", server.takeRequest().path)

        waitFor("song two to start") { controller.nowPlaying.value?.item?.id == 2 && player.volume == 1f }
        assertEquals(listOf("volume=0.0", "seekTo=0", "play", "volume=1.0"), player.calls.toList())
        assertTrue(player.playWhenReady)
        assertNull(controller.block.value)
    }

    @Test
    fun deniedAutoAdvancePausesAndShowsTheReason() {
        playThenAdvance(
            MockResponse().setBody("""{"allowed":true}"""),
            MockResponse().setBody("""{"allowed":false,"reason":"item_limit","params":{"limit":1}}""")
        )

        waitFor("the reason screen") { controller.block.value != null && player.volume == 1f }
        assertEquals("item_limit", controller.block.value?.reason)
        assertEquals(listOf("volume=0.0", "pause", "seekTo=0", "volume=1.0"), player.calls.toList())
        assertFalse(player.playWhenReady)
        // Song one stays the session: nothing started for song two.
        assertNotNull(controller.nowPlaying.value)
        assertEquals(1, controller.nowPlaying.value?.item?.id)
    }

    /** Song one plays, then the child pauses it at 42 s. */
    private fun playThenPause() {
        server.enqueue(allowed("s1"))
        runBlocking { assertTrue(controller.play(group, 0)) }
        assertEquals("/api/play/start", server.takeRequest().path)
        player.positionMs = 42_000
        controller.togglePlay()
        assertFalse(player.playWhenReady)
        player.calls.clear()
    }

    /** Android stops the paused service with the screen off; opening the app starts a new one. */
    private fun restartService() {
        controller.detach()
        player = FakePlayer()
        controller.attach(host())
    }

    @Test
    fun playContinuesAfterTheServiceWasStoppedDuringAPause() {
        playThenPause()
        restartService()

        // Loaded where it was paused, but nothing plays or streams by itself.
        assertEquals(listOf("1", "2"), player.items.map { it.mediaId })
        assertEquals(42_000L, player.positionMs)
        assertEquals(emptyList<String>(), player.calls.toList())

        server.enqueue(MockResponse().setBody("""{"allowed":true}"""))
        controller.togglePlay()
        assertEquals(listOf("prepare", "play"), player.calls.toList())

        // The same session goes on.
        val beat = server.takeRequest()
        assertEquals("/api/play/heartbeat", beat.path)
        assertTrue(beat.body.readUtf8().contains("\"s1\""))
        assertEquals(1, controller.nowPlaying.value?.item?.id)
    }

    @Test
    fun playPreparesAPlayerWhoseConnectionBrokeDuringAPause() {
        playThenPause()
        player.state = Player.STATE_IDLE // what ExoPlayer does after a fatal load error

        server.enqueue(MockResponse().setBody("""{"allowed":true}"""))
        controller.togglePlay()

        assertEquals(listOf("prepare", "play"), player.calls.toList())
        assertEquals(42_000L, player.positionMs)
    }

    @Test
    fun aLongPauseIntoALockoutShowsTheReason() {
        playThenPause()
        restartService()

        server.enqueue(MockResponse().setBody("""{"allowed":false,"reason":"lockout","params":{"until":"07:00"}}"""))
        controller.togglePlay()

        waitFor("the reason screen") { controller.block.value != null }
        assertEquals("lockout", controller.block.value?.reason)
        assertFalse(player.playWhenReady)
    }

    @Test
    fun pauseDuringTheCheckAfterALongPauseStays() {
        playThenPause()
        restartService()

        server.enqueue(
            MockResponse()
                .setBody("""{"allowed":true,"remaining_seconds":600}""")
                .setBodyDelay(300, TimeUnit.MILLISECONDS)
        )
        controller.togglePlay()
        controller.togglePlay()

        waitFor("the answer") { controller.nowPlaying.value?.remainingSeconds != null }
        assertFalse(player.playWhenReady)
    }

    @Test
    fun aServiceStoppedWhilePlayingKeepsThePositionAndStopsCounting() {
        server.enqueue(allowed("s1"))
        server.enqueue(MockResponse().setBody("""{"allowed":true}"""))
        runBlocking { assertTrue(controller.play(group, 0)) }
        server.takeRequest()
        checkNotNull(player.listener).onIsPlayingChanged(true)
        server.takeRequest() // the heartbeat of every resume
        player.positionMs = 42_000
        restartService()
        assertEquals(42_000L, player.positionMs)

        // The time without a player is not playing time.
        Thread.sleep(1_500)
        server.enqueue(MockResponse().setBody("""{"allowed":true}"""))
        controller.togglePlay()
        val body = server.takeRequest().body.readUtf8()
        val total = checkNotNull(Regex(""""played_seconds_total":([0-9.]+)""").find(body)).groupValues[1].toDouble()
        assertTrue("counted $total s", total < 1.0)
    }

    @Test
    fun aStoppedFileIsNotRestored() {
        playThenPause()
        controller.stop()
        restartService()

        assertEquals(emptyList<MediaItem>(), player.items)
        assertNull(controller.player.value)
    }

    // ---- the position when the time runs out (SPEC §5.3) ----

    private val stories = group.copy(id = 2, name = "Moon Pirates", kind = "audiobook")
    private var nowMs = 0L

    /** The app starts: a new controller and player, with what the tablet stored before. */
    private fun startApp(store: OfflineStore? = null) {
        player = FakePlayer()
        val positions = store?.positions ?: PositionMemory(File(dir, "positions.json"))
        controller = PlaybackController(api, CoroutineScope(Dispatchers.Unconfined), { nowMs }, store, positions)
        controller.attach(host())
    }

    private fun lastBeat(): String {
        var body: String? = null
        while (true) {
            val request = server.takeRequest(200, TimeUnit.MILLISECONDS) ?: break
            if (request.path == "/api/play/heartbeat") body = request.body.readUtf8()
        }
        return checkNotNull(body)
    }

    @Test
    fun aDeniedSkipKeepsThePlaceInTheFile() {
        startApp()
        server.enqueue(allowed("s1"))
        runBlocking { assertTrue(controller.play(stories, 0)) }
        player.positionMs = 42_000
        controller.tick()

        // The child skips, but the time is up: the next file may not start.
        server.enqueue(MockResponse().setBody("""{"allowed":true}"""))
        server.enqueue(MockResponse().setBody("""{"allowed":false,"reason":"minute_limit"}"""))
        player.index = 1
        player.positionMs = 0
        checkNotNull(player.listener).onMediaItemTransition(
            MediaItem.Builder().setMediaId("2").build(),
            Player.MEDIA_ITEM_TRANSITION_REASON_SEEK
        )
        waitFor("the reason screen") { controller.block.value != null && player.volume == 1f }

        // The player is back on the first file, where it was.
        assertEquals(0, player.index)
        assertEquals(42_000L, player.positionMs)

        // The next start reports that place, not the start of the other file.
        server.enqueue(MockResponse().setBody("""{"allowed":true}"""))
        server.enqueue(MockResponse().setBody("""{"allowed":false,"reason":"minute_limit"}"""))
        runBlocking { assertFalse(controller.play(stories, 0)) }
        assertTrue(lastBeat().contains("\"position_ms\":42000"))
    }

    @Test
    fun timeUpWithoutAConnectionKeepsThePositionWhenTheAppEnds() {
        startApp()
        server.enqueue(
            MockResponse().setBody(
                """{"allowed":true,"play_session_id":"s1","position_ms":0,"remaining_seconds":60}"""
            )
        )
        runBlocking { assertTrue(controller.play(stories, 0)) }
        player.positionMs = 60_000
        nowMs += 60_000
        server.enqueue(MockResponse().setResponseCode(502)) // the server can't be reached
        controller.tick()
        waitFor("the reason screen") { controller.block.value != null }

        // Android ends the app. The server still has the old position.
        startApp()
        server.enqueue(allowed("s2"))
        runBlocking { assertTrue(controller.play(stories, 0)) }
        assertEquals(60_000L, player.positionMs)
    }

    @Test
    fun aLateAnswerDoesNotReplaceANewerPosition() {
        startApp()
        server.enqueue(allowed("s1"))
        runBlocking { assertTrue(controller.play(stories, 0)) }
        player.positionMs = 42_000
        server.enqueue(
            MockResponse().setBody(
                """{"allowed":true,"remaining_seconds":99}"""
            ).setHeadersDelay(300, TimeUnit.MILLISECONDS)
        )
        checkNotNull(player.listener).onIsPlayingChanged(true)
        player.positionMs = 50_000
        controller.detach() // the service stops while the heartbeat with 42 s is on its way
        waitFor("the answer") { controller.nowPlaying.value?.remainingSeconds != null }

        startApp()
        server.enqueue(allowed("s2"))
        runBlocking { assertTrue(controller.play(stories, 0)) }
        assertEquals(50_000L, player.positionMs)
    }

    @Test
    fun aPlayerWithoutAPositionNeverSendsANegativeOne() {
        startApp()
        server.enqueue(allowed("s1"))
        runBlocking { assertTrue(controller.play(stories, 0)) }
        player.positionMs = Long.MIN_VALUE + 1 // C.TIME_UNSET
        controller.tick()
        server.enqueue(MockResponse().setBody("""{"allowed":true}"""))
        server.enqueue(MockResponse().setBody("""{"allowed":false,"reason":"minute_limit"}"""))
        player.index = 1
        checkNotNull(player.listener).onMediaItemTransition(
            MediaItem.Builder().setMediaId("2").build(),
            Player.MEDIA_ITEM_TRANSITION_REASON_SEEK
        )
        waitFor("the reason screen") { controller.block.value != null && player.volume == 1f }
        assertTrue(lastBeat().contains("\"position_ms\":0"))
    }

    @Test
    fun musicStillStartsFromTheBeginning() {
        startApp()
        server.enqueue(allowed("s1"))
        runBlocking { assertTrue(controller.play(group, 0)) }
        player.positionMs = 60_000
        controller.detach()

        startApp()
        server.enqueue(allowed("s2"))
        runBlocking { assertTrue(controller.play(group, 0)) }
        assertEquals(0L, player.positionMs)
    }

    // ---- the reason when the time is up (SPEC §3.6, §4.3, §8) ----

    /** A story with 60 s left, in a grown-up's "allow now" if [boost]. */
    private fun playWithAMinuteLeft(boost: Boolean = false) {
        startApp()
        val until = if (boost) "\"2026-11-07T14:50:00+01:00\"" else "null"
        server.enqueue(
            MockResponse().setBody(
                """{"allowed":true,"play_session_id":"s1","remaining_seconds":60,"boost_until":$until}"""
            )
        )
        runBlocking { assertTrue(controller.play(stories, 0)) }
        server.takeRequest()
        player.positionMs = 60_000
    }

    private val lockout = """{"allowed":false,"reason":"lockout","params":{"until":"07:00"}}"""

    @Test
    fun theEndOfAllowNowSaysSoAndOkClosesTheFile() {
        playWithAMinuteLeft(boost = true)
        nowMs += 60_000
        server.enqueue(MockResponse().setBody(lockout))
        controller.tick()
        waitFor("the reason screen") { controller.block.value != null }
        assertEquals("lockout", controller.block.value?.reason)
        assertEquals(true, controller.block.value?.afterBoost)
        assertFalse(player.playWhenReady)

        server.enqueue(MockResponse().setBody(lockout))
        controller.dismissBlock()
        assertNull(controller.nowPlaying.value)
        assertTrue("clearMediaItems" in player.calls)
        controller.tick()
        assertNull(controller.nowPlaying.value)
        assertNull(controller.block.value)

        // The next allowed start goes on there: the server has the position.
        waitFor("the last heartbeat") { server.requestCount == 3 }
        assertTrue(lastBeat().contains("\"position_ms\":60000"))
    }

    @Test
    fun theNormalLimitDoesNotMentionExtraTime() {
        playWithAMinuteLeft()
        nowMs += 60_000
        server.enqueue(MockResponse().setBody("""{"allowed":false,"reason":"minute_limit"}"""))
        controller.tick()
        waitFor("the reason screen") { controller.block.value != null }
        assertEquals(Block("minute_limit"), controller.block.value)
    }

    @Test
    fun noAnswerAtTimeUpStillShowsAReason() {
        playWithAMinuteLeft(boost = true)
        nowMs += 60_000
        server.enqueue(MockResponse().setBody(lockout).setHeadersDelay(1, TimeUnit.SECONDS))
        controller.tick()
        assertFalse(player.playWhenReady)
        controller.tick()
        assertNull(controller.block.value)

        nowMs += PlaybackController.ANSWER_WAIT_MS
        controller.tick()
        assertEquals(Block(PlaybackController.PAUSE_REASON, afterBoost = true), controller.block.value)

        // The server's reason replaces it once it is there.
        waitFor("the server's reason") { controller.block.value?.reason == "lockout" }
    }

    @Test
    fun aLateYesRemovesTheLocalReasonAndPlaysOn() {
        playWithAMinuteLeft()
        nowMs += 60_000
        server.enqueue(
            MockResponse()
                .setBody("""{"allowed":true,"remaining_seconds":300}""")
                .setHeadersDelay(500, TimeUnit.MILLISECONDS)
        )
        controller.tick()
        nowMs += PlaybackController.ANSWER_WAIT_MS
        controller.tick()
        assertNotNull(controller.block.value)

        waitFor("the story to go on") { player.playWhenReady }
        assertNull(controller.block.value)
    }

    @Test
    fun aLateYesAfterOkDoesNotStartTheFileAgain() {
        playWithAMinuteLeft()
        nowMs += 60_000
        server.enqueue(
            MockResponse()
                .setBody("""{"allowed":true,"remaining_seconds":300}""")
                .setHeadersDelay(300, TimeUnit.MILLISECONDS)
        )
        server.enqueue(MockResponse().setBody("""{"allowed":true}"""))
        controller.tick()
        nowMs += PlaybackController.ANSWER_WAIT_MS
        controller.tick()
        controller.dismissBlock()

        Thread.sleep(600)
        assertFalse(player.playWhenReady)
        assertNull(controller.nowPlaying.value)
    }

    @Test
    fun aServiceStoppedDuringTheQuestionStillShowsAReason() {
        playWithAMinuteLeft()
        nowMs += 60_000
        server.enqueue(MockResponse().setResponseCode(404).setBody("""{"reason":"unknown_session"}"""))
        server.enqueue(MockResponse().setResponseCode(503)) // and the new start fails too
        controller.tick()
        waitFor("both requests") { server.requestCount == 3 }
        restartService()
        nowMs += 60_000
        controller.tick()
        assertEquals(PlaybackController.PAUSE_REASON, controller.block.value?.reason)
    }

    @Test
    fun aRefusedStreamGetsItsReason() {
        playWithAMinuteLeft(boost = true)
        player.state = Player.STATE_IDLE // the grown-up stopped the extra time: the stream answers 403
        nowMs += PlaybackController.HEARTBEAT_MS
        server.enqueue(MockResponse().setBody(lockout))
        controller.tick()
        waitFor("the reason screen") { controller.block.value != null }
        assertEquals(true, controller.block.value?.afterBoost)
    }

    @Test
    fun aFileTheChildPausedIsLeftAloneWhenTheTimeEnds() {
        playWithAMinuteLeft()
        controller.togglePlay()
        nowMs += 120_000
        controller.tick()
        controller.tick()
        assertEquals(1, server.requestCount)
        assertNull(controller.block.value)
        assertNotNull(controller.nowPlaying.value)
    }

    @Test
    fun playAfterTheTimeEndedDuringAPauseShowsAReasonWithoutAnAnswer() {
        playWithAMinuteLeft()
        controller.togglePlay()
        nowMs += 120_000
        controller.tick()
        server.enqueue(MockResponse().setBody(lockout).setHeadersDelay(1, TimeUnit.SECONDS))
        controller.togglePlay()
        assertFalse(player.playWhenReady)

        // Pressing again doesn't start the wait over.
        nowMs += PlaybackController.ANSWER_WAIT_MS - 1_000
        controller.togglePlay()
        controller.tick()
        assertNull(controller.block.value)
        nowMs += 1_000
        controller.tick()
        assertEquals(PlaybackController.PAUSE_REASON, controller.block.value?.reason)
    }

    /** A tablet with both stories downloaded and 1 minute of playing a day. */
    private fun offlineStore(): OfflineStore {
        val offline = File(dir, "offline").apply { mkdirs() }
        File(offline, "media").mkdirs()
        listOf("1", "2").forEach { File(offline, "media/$it").writeText("x") }
        val snapshot =
            Snapshot(
                serverTime = "2026-11-07T12:00:00+01:00",
                timeZone = "Europe/Berlin",
                groupIds = listOf(2),
                rules = listOf(SnapshotRule(1, days = (0..6).toList(), allGroups = true, maxMinutes = 1)),
                usage = SnapshotUsage("2026-11-07")
            )
        File(offline, "snapshot.json").writeText(ApiJson.encodeToString(Snapshot.serializer(), snapshot))
        val context =
            object : ContextWrapper(null) {
                override fun getFilesDir(): File = dir
            }
        val noon = 1_794_049_200_000L // 2026-11-07 12:00 in Berlin
        return OfflineStore(context, http, api, TrustedClock({ nowMs }, { noon + nowMs }, { null }))
    }

    @Test
    fun timeUpOfflineContinuesThereTheNextDay() {
        startApp(offlineStore())
        server.shutdown()
        runBlocking { assertTrue(controller.play(stories, 0)) }
        checkNotNull(player.listener).onIsPlayingChanged(true)
        player.positionMs = 60_000
        nowMs += 60_000
        controller.tick()
        assertEquals("minute_limit", controller.block.value?.reason)
        assertFalse(player.playWhenReady)

        // The next day, still offline, after Android ended the app.
        nowMs += TimeUnit.DAYS.toMillis(1)
        startApp(offlineStore())
        runBlocking { assertTrue(controller.play(stories, 0)) }
        assertEquals(60_000L, player.positionMs)
    }

    @Test
    fun aNewPlayerForAnotherKindDoesNotResetTheOfflinePosition() {
        val store = offlineStore()
        startApp(store)
        server.shutdown()
        runBlocking { assertTrue(controller.play(stories, 0)) }
        checkNotNull(player.listener).onIsPlayingChanged(true)
        player.positionMs = 30_000
        nowMs += 30_000
        player = FakePlayer() // the service builds a video player, which stands at 0
        val film = stories.copy(id = 3, kind = "video", items = listOf(LibraryItem(2, "Two", 200.0)))
        runBlocking { assertTrue(controller.play(film, 0)) }

        waitFor("the queued play") { store.pendingEvents().isNotEmpty() }
        assertEquals(30_000L, store.pendingEvents().single().positionMs)
        assertEquals(30_000L, store.positions.latest(1))
    }
}

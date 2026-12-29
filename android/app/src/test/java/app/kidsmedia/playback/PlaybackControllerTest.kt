package app.kidsmedia.playback

import androidx.media3.common.MediaItem
import androidx.media3.common.Player
import app.kidsmedia.data.Credentials
import app.kidsmedia.data.KidsApi
import app.kidsmedia.data.LibraryGroup
import app.kidsmedia.data.LibraryItem
import app.kidsmedia.data.buildHttpClient
import java.lang.reflect.Proxy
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
    private lateinit var controller: PlaybackController
    private var player = FakePlayer()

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
                    "prepare" -> {
                        state = Player.STATE_READY
                        calls += "prepare"
                    }
                    "setMediaItems" -> {
                        items = (args[0] as List<*>).map { it as MediaItem }
                        positionMs = args[2] as Long
                    }
                    "getPlaybackState" -> return@newProxyInstance state
                    "getCurrentPosition" -> return@newProxyInstance positionMs
                    "getCurrentMediaItem" -> return@newProxyInstance items.firstOrNull()
                    "getPlayWhenReady" -> return@newProxyInstance playWhenReady
                    "seekTo" -> calls += "seekTo=${args.last()}"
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
        val credentials = FakeCredentials(server.url("/").toString().trimEnd('/'), "secret-token")
        val api = KidsApi(buildHttpClient(credentials), credentials)
        controller = PlaybackController(api, CoroutineScope(Dispatchers.Unconfined), { System.nanoTime() / 1_000_000 })
        controller.attach(host())
    }

    private fun host() = object : PlayerHost {
        override fun playerFor(video: Boolean): Player = player.proxy
    }

    @After
    fun tearDown() {
        server.shutdown()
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
}

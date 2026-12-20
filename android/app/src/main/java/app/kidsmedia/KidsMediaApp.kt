package app.kidsmedia

import android.app.Application
import android.os.SystemClock
import android.util.Log
import app.kidsmedia.activities.ActivityStore
import app.kidsmedia.activities.SpeechCache
import app.kidsmedia.data.AudioOutputReport
import app.kidsmedia.data.KidsApi
import app.kidsmedia.data.Prefs
import app.kidsmedia.data.buildHttpClient
import app.kidsmedia.offline.OfflineStore
import app.kidsmedia.playback.AudioOutput
import app.kidsmedia.playback.PlaybackController
import app.kidsmedia.playback.VolumeLimiter
import app.kidsmedia.update.Updater
import coil3.ImageLoader
import coil3.PlatformContext
import coil3.SingletonImageLoader
import coil3.disk.DiskCache
import coil3.disk.directory
import coil3.network.okhttp.OkHttpNetworkFetcherFactory
import java.io.IOException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import okhttp3.OkHttpClient

/** Process-wide objects shared by the UI and the playback service. */
class Graph(val app: Application) {
    val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    val prefs = Prefs(app, scope)
    val http: OkHttpClient = buildHttpClient(prefs)
    val api = KidsApi(http, prefs)
    val offline = OfflineStore(app, http, api)
    val playback = PlaybackController(api, scope, { SystemClock.elapsedRealtime() }, offline)
    val updater = Updater(app, http, api)
    val volume = VolumeLimiter(app, prefs.volumePolicy)
    val activities = ActivityStore(app)
    val speech = SpeechCache(app, http, api)

    private var reportedOutput: AudioOutput? = null
    private val reporting = Mutex()

    /**
     * Tell the server about the headphones or Bluetooth device media plays through, so the
     * parent can give them a cap of their own (SPEC §5.1). Once per output and process;
     * a failed report is tried again with the next library refresh. One at a time: the
     * output watcher and the library refresh may both call this.
     */
    suspend fun reportAudioOutput() {
        reporting.withLock {
            val output = volume.output.value ?: return
            if (output == reportedOutput || prefs.pairing.value == null) return
            try {
                val caps = api.reportAudioOutput(AudioOutputReport(output.key, output.kind, output.name))
                reportedOutput = output
                prefs.saveOutputCaps(caps.audioOutputs)
            } catch (e: IOException) {
                Log.w("kidsmedia", "audio output: $e")
            }
        }
    }
}

class KidsMediaApp :
    Application(),
    SingletonImageLoader.Factory {
    lateinit var graph: Graph
        private set

    override fun onCreate() {
        super.onCreate()
        graph =
            Graph(this).also { g ->
                g.volume.start(g.scope)
                g.scope.launch { g.volume.output.collect { g.reportAudioOutput() } }
            }
    }

    /** Thumbnails need the device token too; their URLs are immutable (SPEC §6.4). */
    override fun newImageLoader(context: PlatformContext): ImageLoader = ImageLoader
        .Builder(context)
        .components { add(OkHttpNetworkFetcherFactory(callFactory = { graph.http })) }
        .diskCache {
            DiskCache
                .Builder()
                .directory(cacheDir.resolve("thumbs"))
                .maxSizeBytes(100L * 1024 * 1024)
                .build()
        }.build()
}

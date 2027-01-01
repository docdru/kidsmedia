package app.kidsmedia.offline

import app.kidsmedia.data.ApiJson
import java.io.File
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.builtins.MapSerializer
import kotlinx.serialization.builtins.serializer

/** Where a file stopped. [sent]: the server has this position too. */
@Serializable
data class StoredPosition(@SerialName("position_ms") val positionMs: Long, val sent: Boolean = false)

/**
 * The tablet's own memory of where each file stopped (SPEC §5.3).
 *
 * The server keeps the positions, but it only learns them from heartbeats and offline plays. When
 * the time runs out without a connection, or Android ends the app, the last one would be lost and
 * the file would start from an old position, often 0.
 */
class PositionMemory(private val file: File) {
    private val serializer = MapSerializer(Int.serializer(), StoredPosition.serializer())
    private var cache: Map<Int, StoredPosition>? = null

    /** The last position known here; for starts without the server. */
    @Synchronized
    fun latest(mediaId: Int): Long? = load()[mediaId]?.positionMs

    /** A position the server may not have; it wins over the one in the server's answer. */
    @Synchronized
    fun unsent(mediaId: Int): Long? = load()[mediaId]?.takeIf { !it.sent }?.positionMs

    /** The file is at [positionMs]. A position the server already has stays marked as sent. */
    @Synchronized
    fun note(mediaId: Int, positionMs: Long, sent: Boolean) {
        val known = load()[mediaId]?.let { it.sent && it.positionMs == positionMs } ?: false
        save(load() + (mediaId to StoredPosition(positionMs, sent || known)))
    }

    /** The server has [positionMs] now. A newer position noted in the meantime stays unsent. */
    @Synchronized
    fun markSent(mediaId: Int, positionMs: Long) {
        if (load()[mediaId]?.positionMs == positionMs) note(mediaId, positionMs, sent = true)
    }

    /** A fresh library brings the server's positions, so the ones it already had can go. */
    @Synchronized
    fun dropSent() = save(load().filterValues { !it.sent })

    /** The tablet is paired anew: another server or child has other files and positions. */
    @Synchronized
    fun clear() = save(emptyMap())

    private fun load(): Map<Int, StoredPosition> = cache
        ?: (runCatching { ApiJson.decodeFromString(serializer, file.readText()) }.getOrNull() ?: emptyMap())
            .also { cache = it }

    private fun save(value: Map<Int, StoredPosition>) {
        if (value == load()) return
        cache = value
        // A full disk must not stop playback; the position then lasts as long as the app runs.
        runCatching {
            val tmp = File(file.path + ".tmp")
            tmp.writeText(ApiJson.encodeToString(serializer, value))
            tmp.renameTo(file)
        }
    }
}

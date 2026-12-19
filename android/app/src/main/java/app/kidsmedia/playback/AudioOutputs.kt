package app.kidsmedia.playback

import android.media.AudioDeviceInfo

/**
 * Headphones or a Bluetooth device the tablet plays through (SPEC §5.1). The built-in
 * speaker is no [AudioOutput]: it is `null` and always uses the tablet's own cap.
 *
 * [key] is stable for the same device and is what the server stores the cap under:
 * `wired`, `bt:<address>` or `usb:<product name>`. Android may hand out an anonymized
 * Bluetooth address; it is still stable for the same headphones.
 */
data class AudioOutput(val key: String, val kind: String, val name: String) {
    companion object {
        const val BLUETOOTH = "bluetooth"
        const val WIRED = "wired"
        const val USB = "usb"
        const val MAX_KEY = 120
        const val MAX_NAME = 80
    }
}

/** What Android says about one output device; plain values so the choice is testable. */
data class OutputDevice(val type: Int, val address: String, val productName: String)

/**
 * The tablet's cap ([percent], for the speaker and every output without one of its own)
 * plus caps per output key. A cap of 100 or more means no cap on that output.
 */
data class VolumePolicy(val percent: Int? = null, val outputs: Map<String, Int> = emptyMap()) {
    fun percentFor(output: AudioOutput?): Int? = output?.let { outputs[it.key] } ?: percent
}

object AudioOutputs {
    // Android routes media to the first connected output in this order (its media
    // strategy): Bluetooth, then USB and wired headphones, then the speaker.
    private val BLUETOOTH_TYPES =
        listOf(
            AudioDeviceInfo.TYPE_BLE_HEADSET,
            AudioDeviceInfo.TYPE_BLE_SPEAKER,
            AudioDeviceInfo.TYPE_BLUETOOTH_A2DP,
            AudioDeviceInfo.TYPE_HEARING_AID
        )
    private val WIRED_TYPES = listOf(AudioDeviceInfo.TYPE_WIRED_HEADPHONES, AudioDeviceInfo.TYPE_WIRED_HEADSET)
    private val USB_TYPES = listOf(AudioDeviceInfo.TYPE_USB_HEADSET, AudioDeviceInfo.TYPE_USB_DEVICE)
    private val ORDER = BLUETOOTH_TYPES + WIRED_TYPES + USB_TYPES

    /** The output media plays through now, or null for the built-in speaker. */
    fun active(devices: List<OutputDevice>): AudioOutput? {
        val device = ORDER.firstNotNullOfOrNull { type -> devices.firstOrNull { it.type == type } } ?: return null
        val product = device.productName.trim()
        val name = product.take(AudioOutput.MAX_NAME)
        return when (device.type) {
            in BLUETOOTH_TYPES ->
                AudioOutput(
                    key("bt:", device.address.trim().ifEmpty { product }.ifEmpty { "unknown" }),
                    AudioOutput.BLUETOOTH,
                    name
                )
            in WIRED_TYPES -> AudioOutput(AudioOutput.WIRED, AudioOutput.WIRED, name)
            else -> AudioOutput(key("usb:", product.ifEmpty { "device" }), AudioOutput.USB, name)
        }
    }

    private fun key(prefix: String, id: String): String = (prefix + id).take(AudioOutput.MAX_KEY)
}

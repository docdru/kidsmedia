package app.kidsmedia.playback

import android.media.AudioDeviceInfo
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** Which output media plays through, and which cap holds there (SPEC §5.1). */
class AudioOutputsTest {
    private val speaker = OutputDevice(AudioDeviceInfo.TYPE_BUILTIN_SPEAKER, "", "Tab")
    private val headset = OutputDevice(AudioDeviceInfo.TYPE_BLUETOOTH_A2DP, "XX:XX:XX:XX:12:34", "Kids headset")
    private val wired = OutputDevice(AudioDeviceInfo.TYPE_WIRED_HEADPHONES, "", "")

    @Test
    fun theSpeakerIsNoOutput() {
        assertNull(AudioOutputs.active(listOf(speaker)))
        assertNull(AudioOutputs.active(emptyList()))
        // A Bluetooth headset for calls only doesn't carry media.
        assertNull(AudioOutputs.active(listOf(speaker, OutputDevice(AudioDeviceInfo.TYPE_BLUETOOTH_SCO, "a", "b"))))
    }

    @Test
    fun bluetoothWinsOverWiredAndSpeaker() {
        assertEquals(
            AudioOutput("bt:XX:XX:XX:XX:12:34", AudioOutput.BLUETOOTH, "Kids headset"),
            AudioOutputs.active(listOf(speaker, wired, headset))
        )
        assertEquals(AudioOutput("wired", AudioOutput.WIRED, ""), AudioOutputs.active(listOf(speaker, wired)))
    }

    @Test
    fun keysFallBackToTheNameAndStayShort() {
        val noAddress = headset.copy(address = "")
        assertEquals("bt:Kids headset", AudioOutputs.active(listOf(noAddress))?.key)
        assertEquals("bt:unknown", AudioOutputs.active(listOf(noAddress.copy(productName = " ")))?.key)
        val usb = OutputDevice(AudioDeviceInfo.TYPE_USB_HEADSET, "", "x".repeat(300))
        val output = AudioOutputs.active(listOf(usb))!!
        assertEquals(AudioOutput.USB, output.kind)
        assertEquals(AudioOutput.MAX_KEY, output.key.length)
        assertEquals(AudioOutput.MAX_NAME, output.name.length)
    }

    @Test
    fun anOutputsOwnCapWinsElseTheTablets() {
        val bt = AudioOutputs.active(listOf(headset))
        val policy = VolumePolicy(40, mapOf("bt:XX:XX:XX:XX:12:34" to 100, "wired" to 70))
        assertEquals(100, policy.percentFor(bt))
        assertNull(VolumeLimiter.capIndex(15, policy.percentFor(bt))) // 100 = no cap
        assertEquals(70, policy.percentFor(AudioOutput("wired", AudioOutput.WIRED, "")))
        assertEquals(40, policy.percentFor(null)) // speaker
        assertEquals(40, policy.percentFor(AudioOutput("bt:other", AudioOutput.BLUETOOTH, "")))
        assertNull(VolumePolicy(null).percentFor(null))
    }
}

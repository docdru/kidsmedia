package app.kidsmedia.playback

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class MayControlTest {
    @Test
    fun onlyThisAppAndTrustedControllers() {
        assertTrue(mayControl(uid = 10_001, ownUid = 10_001, trusted = false))
        assertTrue(mayControl(uid = 1_000, ownUid = 10_001, trusted = true))
        assertFalse(mayControl(uid = 10_002, ownUid = 10_001, trusted = false))
    }
}

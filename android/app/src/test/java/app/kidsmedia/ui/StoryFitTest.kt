package app.kidsmedia.ui

import org.junit.Assert.assertEquals
import org.junit.Test

class StoryFitTest {
    @Test
    fun `a tablet held upright stacks the parts`() {
        assertEquals(StoryFit.STACKED, storyFit(600f, 960f, 1f))
        assertEquals(StoryFit.STACKED, storyFit(839f, 1200f, 1f))
    }

    @Test
    fun `a large tablet in landscape keeps the full size, with and without the mini player`() {
        assertEquals(StoryFit.ROOMY, storyFit(1280f, 800f, 1f))
        assertEquals(StoryFit.ROOMY, storyFit(1280f, 800f - 104f, 1f))
    }

    @Test
    fun `a small tablet in landscape uses the small sizes, with and without the mini player`() {
        assertEquals(StoryFit.SHORT, storyFit(1006f, 601f, 1f))
        assertEquals(StoryFit.SHORT, storyFit(1006f, 601f - 104f, 1f))
    }

    @Test
    fun `too low a screen scrolls`() {
        assertEquals(StoryFit.SHORT_SCROLLING, storyFit(900f, 400f, 1f))
    }

    @Test
    fun `larger system text needs more height`() {
        assertEquals(StoryFit.SHORT, storyFit(1280f, 696f, 1.3f))
        assertEquals(StoryFit.SHORT_SCROLLING, storyFit(1006f, 497f, 1.3f))
        // Smaller text doesn't shrink the fixed parts.
        assertEquals(StoryFit.SHORT_SCROLLING, storyFit(1006f, 480f, 0.85f))
    }
}

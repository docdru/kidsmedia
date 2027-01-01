package app.kidsmedia.ui

/** How the story screen (SPEC §13.7) is laid out in the space it has. */
enum class StoryFit {
    /** A tablet held upright: the parts are stacked and the screen scrolls. */
    STACKED,

    /** Landscape in full size; nothing scrolls but the story text. */
    ROOMY,

    /** Landscape on a low screen, or above the mini player: smaller sizes; still only the story text scrolls. */
    SHORT,

    /** Too low even for [SHORT]: the whole screen scrolls. */
    SHORT_SCROLLING
}

/** Below this width (a tablet held upright) the activity screens stack their parts. */
internal const val NARROW_DP = 840f

/** What the landscape layouts need at least, and how much of that is text, which grows with the system's text size. */
private const val ROOMY_DP = 660f
private const val ROOMY_TEXT_DP = 260f
private const val SHORT_DP = 485f
private const val SHORT_TEXT_DP = 200f

/** [height] is what's left above the mini player; both sizes in dp. */
fun storyFit(width: Float, height: Float, fontScale: Float): StoryFit {
    val larger = (fontScale - 1f).coerceAtLeast(0f)
    return when {
        width < NARROW_DP -> StoryFit.STACKED
        height >= ROOMY_DP + ROOMY_TEXT_DP * larger -> StoryFit.ROOMY
        height >= SHORT_DP + SHORT_TEXT_DP * larger -> StoryFit.SHORT
        else -> StoryFit.SHORT_SCROLLING
    }
}

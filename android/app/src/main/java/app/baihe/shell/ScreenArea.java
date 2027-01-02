package app.baihe.shell;

/** Turns a finger drag on the screen into the box to read: kept inside the screen, and refused when it is too small to hold text. */
final class ScreenArea {
    private ScreenArea() {}

    /** The smallest box, in dp, that is worth a read; a tap or a stray touch is a cancel instead. */
    static final int MIN_DP = 40;

    /** {left, top, width, height} in pixels, clipped to the screen, or null when either side is under `minPx`. */
    static int[] box(float x1, float y1, float x2, float y2, int screenW, int screenH, int minPx) {
        int left = clamp(Math.round(Math.min(x1, x2)), 0, screenW);
        int right = clamp(Math.round(Math.max(x1, x2)), 0, screenW);
        int top = clamp(Math.round(Math.min(y1, y2)), 0, screenH);
        int bottom = clamp(Math.round(Math.max(y1, y2)), 0, screenH);
        if (right - left < minPx || bottom - top < minPx) return null;
        return new int[] {left, top, right - left, bottom - top};
    }

    private static int clamp(int v, int lo, int hi) {
        return Math.max(lo, Math.min(hi, v));
    }
}

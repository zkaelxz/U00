package app.baihe.shell;

/** Tells a page picture that has not been drawn yet from a real one, by how little its pixels differ. */
final class StripCheck {
    /** A picture whose samples differ by less than this is taken for a page still being drawn. */
    private static final int BLANK_RANGE = 10;

    private StripCheck() {}

    /** True when the sampled brightness values (0 to 255) are all but identical; no samples is not blank. */
    static boolean looksBlank(int[] samples) {
        if (samples == null || samples.length == 0) return false;
        int low = 255;
        int high = 0;
        for (int sample : samples) {
            low = Math.min(low, sample);
            high = Math.max(high, sample);
        }
        return high - low < BLANK_RANGE;
    }

    /** Device pixels a crop may fall short by before it counts as cut: rounding alone gives one or two. */
    private static final int CLIP_SLACK = 3;

    /**
     * True when the crop that fits in the photo is smaller than the box asked for, or the box starts
     * left of the screen. Such a strip joins to its neighbour with rows or columns missing, so it is
     * never kept.
     */
    static boolean clipped(double left, int wantedW, int wantedH, int gotW, int gotH, double scale) {
        return left * scale < -CLIP_SLACK || gotW < wantedW - CLIP_SLACK || gotH < wantedH - CLIP_SLACK;
    }
}

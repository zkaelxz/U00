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

    /**
     * Device pixels a crop may fall short by: the scale comes from a whole-number viewport width,
     * so it is off by a fraction of a percent, and the script accepts a page up to 2 CSS pixels
     * wider than the screen. A real cut (a bar over the view) is far larger than this.
     */
    private static double slack(int wanted, double scale) {
        return Math.ceil(3 * Math.max(scale, 1)) + wanted / 300.0;
    }

    /**
     * True when the crop that fits in the photo is smaller than the box asked for, or the box starts
     * left of the screen. Such a strip joins to its neighbour with rows or columns missing, so it is
     * never kept.
     */
    static boolean clipped(double left, int wantedW, int wantedH, int gotW, int gotH, double scale) {
        return left * scale < -slack(wantedW, scale) || gotW < wantedW - slack(wantedW, scale)
                || gotH < wantedH - slack(wantedH, scale);
    }
}

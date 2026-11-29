package app.baihe.shell;

import java.util.Map;
import java.util.TreeMap;

/** Finds rows repeated across the seam of two consecutive photographed pages, and words the closing line's part. */
final class PageSeams {
    /** Rows kept from each end of a page: more than any seam overlap a scroll step could leave. */
    static final int KEEP = 600;
    /** Fewer repeated rows than this is two pages that happen to look alike. */
    static final int MIN_ROWS = 8;
    private static final int SAMPLES = 24;

    private static final class Ends {
        final int[] head;
        final int[] tail;

        Ends(int[] head, int[] tail) {
            this.head = head;
            this.tail = tail;
        }
    }

    private final Map<Integer, Ends> pages = new TreeMap<>();

    /** One row's fingerprint: a coarse brightness at {@link #SAMPLES} spread columns, so JPEG-free photos of the same rows agree. */
    static int rowHash(int[] pixels, int width) {
        int hash = 17;
        for (int i = 0; i < SAMPLES; i++) {
            int px = pixels[Math.min(width - 1, i * width / SAMPLES)];
            int luma = (((px >> 16) & 255) * 299 + ((px >> 8) & 255) * 587 + (px & 255) * 114) / 1000;
            hash = hash * 31 + (luma >> 4);
        }
        return hash;
    }

    /**
     * The number of rows at the start of {@code next} that repeat the end of {@code prev}, or 0.
     * Rows of one flat colour are not evidence, so a window must hold at least three different rows.
     */
    static int repeatedRows(int[] prev, int[] next) {
        for (int k = Math.min(prev.length, next.length); k >= MIN_ROWS; k--) {
            int from = prev.length - k;
            boolean same = true;
            java.util.HashSet<Integer> distinct = new java.util.HashSet<>();
            for (int i = 0; i < k && same; i++) {
                same = prev[from + i] == next[i];
                distinct.add(next[i]);
            }
            if (same && distinct.size() >= 3) return k;
        }
        return 0;
    }

    /** Remembers a page's first and last rows' fingerprints; {@code number} is its place in the chapter. */
    synchronized void add(int number, int[] rows) {
        int keep = Math.min(KEEP, rows.length);
        pages.put(number, new Ends(java.util.Arrays.copyOfRange(rows, 0, keep),
                java.util.Arrays.copyOfRange(rows, rows.length - keep, rows.length)));
    }

    synchronized void reset() {
        pages.clear();
    }

    /** "p13-p14 40 rows, p20-p21 12 rows" for consecutive pages whose seam repeats rows, or empty. */
    synchronized String text() {
        StringBuilder out = new StringBuilder();
        int shown = 0;
        for (Map.Entry<Integer, Ends> e : pages.entrySet()) {
            Ends next = pages.get(e.getKey() + 1);
            if (next == null) continue;
            int rows = repeatedRows(e.getValue().tail, next.head);
            if (rows == 0) continue;
            if (shown++ < 4) out.append(out.length() > 0 ? ", " : "").append('p').append(e.getKey()).append("-p").append(e.getKey() + 1)
                    .append(' ').append(rows).append(" rows");
        }
        if (shown > 4) out.append(" and ").append(shown - 4).append(" more");
        return out.toString();
    }
}

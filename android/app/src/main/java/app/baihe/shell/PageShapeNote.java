package app.baihe.shell;

import java.util.ArrayList;
import java.util.List;
import java.util.Locale;

/** Judges each joined page's shape against its canvas and words the closing line's "Page shape check". */
final class PageShapeNote {
    /** A joined page whose height-to-width ratio differs from the canvas's by more than this lost or repeated rows. */
    static final double TOLERANCE = 0.015;
    private static final int WORST = 3;

    private static final class Entry {
        final String key;
        final double off;
        final String detail;

        Entry(String key, double off, String detail) {
            this.key = key;
            this.off = off;
            this.detail = detail;
        }
    }

    private int checked;
    private int off;
    private final List<Entry> worst = new ArrayList<>();

    synchronized void reset() {
        checked = 0;
        off = 0;
        worst.clear();
    }

    /**
     * {@code info} is the page script's "cssWidth,cssHeight,screenHeight,scaleAtStart,scaleAtEnd|top+rows,..."
     * and {@code gotW} x {@code gotH} the joined picture. Anything that does not parse is not counted.
     */
    synchronized void record(String key, String info, int gotW, int gotH) {
        if (info == null || gotW <= 0 || gotH <= 0) return;
        int bar = info.indexOf('|');
        String[] head = (bar < 0 ? info : info.substring(0, bar)).split(",");
        if (head.length != 5) return;
        double cssW;
        double cssH;
        try {
            cssW = Double.parseDouble(head[0]);
            cssH = Double.parseDouble(head[1]);
        } catch (NumberFormatException e) {
            return;
        }
        if (cssW <= 0 || cssH <= 0) return;
        checked++;
        double want = cssH / cssW;
        double got = (double) gotH / gotW;
        double diff = got / want - 1;
        if (Math.abs(diff) <= TOLERANCE) return;
        off++;
        String detail = String.format(Locale.ROOT, "%s %s %d%%: canvas %sx%s, screen %s, scale %s>%s, strips %s, got %dx%d",
                key, diff < 0 ? "short" : "tall", Math.round(Math.abs(diff) * 100), head[0], head[1], head[2], head[3], head[4],
                bar < 0 ? "?" : info.substring(bar + 1), gotW, gotH);
        worst.add(new Entry(key, Math.abs(diff), detail));
        worst.sort((a, b) -> Double.compare(b.off, a.off));
        while (worst.size() > WORST) worst.remove(worst.size() - 1);
    }

    /** "9 of 65 off (p13 short 6%: ...)", "all 65 match their canvas", or empty when no page was photographed. */
    synchronized String text() {
        if (checked == 0) return "";
        if (off == 0) return "all " + checked + " photographed pages match their canvas";
        StringBuilder out = new StringBuilder().append(off).append(" of ").append(checked).append(" off (");
        for (int i = 0; i < worst.size(); i++) out.append(i > 0 ? "; " : "").append(worst.get(i).detail);
        return out.append(')').toString();
    }
}

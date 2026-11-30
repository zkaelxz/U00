package app.baihe.shell;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

/** Which finished chapters a "start anew" touches: the chosen ones, or every one of their series. */
final class GrabClear {
    private GrabClear() {}

    /** Enough rows for the picker to stay short; the newest first. */
    static final int MAX_PICK = 50;

    /** A chapter the picker offers, once however many history rows point at it. */
    static final class Choice {
        final String url;
        final String name;

        Choice(String url, String name) {
            this.url = url;
            this.name = name;
        }
    }

    /** Newest history rows with an address, one per chapter. */
    static List<Choice> choices(List<GrabQueue.Done> history) {
        Map<String, Choice> seen = new LinkedHashMap<>();
        List<GrabQueue.Done> rows = new ArrayList<>(history);
        rows.sort((a, b) -> Long.compare(b.at, a.at));
        for (GrabQueue.Done row : rows) {
            String key = SeriesRun.key(row.url);
            if (key.isEmpty() || seen.containsKey(key)) continue;
            seen.put(key, new Choice(row.url, row.name.isEmpty() ? key : row.name));
            if (seen.size() >= MAX_PICK) break;
        }
        return new ArrayList<>(seen.values());
    }

    /**
     * Two chapters are one series when they share a site and the folder their path sits in. The PC may group a
     * series by the site's own id instead; this only decides which of this phone's finished rows are forgotten.
     */
    static boolean sameSeries(String a, String b) {
        String ka = SeriesRun.key(a);
        String kb = SeriesRun.key(b);
        if (ka.isEmpty() || kb.isEmpty()) return false;
        int ia = ka.lastIndexOf('/');
        int ib = kb.lastIndexOf('/');
        // A chapter with no folder of its own (the site's root) is never merged with another.
        if (ia <= ka.indexOf('/') || ib <= kb.indexOf('/')) return ka.equals(kb);
        return ka.substring(0, ia).equals(kb.substring(0, ib));
    }

    /** The finished-chapter keys to forget: the chosen chapters, plus each one's whole series when asked. */
    static Set<String> keysToForget(List<String> chosenUrls, boolean wholeSeries, Set<String> doneKeys,
                                    List<GrabQueue.Done> history) {
        Set<String> out = new LinkedHashSet<>();
        for (String chosen : chosenUrls) {
            String key = SeriesRun.key(chosen);
            if (!key.isEmpty()) out.add(key);
            if (!wholeSeries) continue;
            for (String done : doneKeys) if (sameSeries("https://" + done, chosen)) out.add(done);
            for (GrabQueue.Done row : history) {
                String rowKey = SeriesRun.key(row.url);
                if (!rowKey.isEmpty() && sameSeries(row.url, chosen)) out.add(rowKey);
            }
        }
        return out;
    }

    /** The finished-chapter list (as stored) without these keys. */
    static String withoutDone(String json, Set<String> keys) {
        Set<String> done = SeriesRun.doneKeys(json);
        done.removeAll(keys);
        return new org.json.JSONArray(done).toString();
    }

    /** The history without the rows of these chapters. */
    static List<GrabQueue.Done> withoutRows(List<GrabQueue.Done> history, Set<String> keys) {
        List<GrabQueue.Done> kept = new ArrayList<>();
        for (GrabQueue.Done row : history) if (!keys.contains(SeriesRun.key(row.url))) kept.add(row);
        return kept;
    }

    /** The meter line under "Clear cache": what the PC keeps of finished Quick read pages. */
    static String cacheLine(long bytes, int pages, int oldestDays) {
        if (pages <= 0) return "The PC keeps no finished pages.";
        long mb = Math.max(1, Math.round(bytes / (1024.0 * 1024.0)));
        return "Quick read cache on the PC: " + mb + " MB in " + pages + (pages == 1 ? " page" : " pages")
                + ", the oldest " + oldestDays + (oldestDays == 1 ? " day" : " days") + " old.";
    }

    /** Whole days typed for "older than"; -1 when it is not a number from 0 to 3650. */
    static int parseDays(String typed) {
        String t = typed == null ? "" : typed.trim();
        if (!t.matches("\\d{1,4}")) return -1;
        int days = Integer.parseInt(t);
        return days <= 3650 ? days : -1;
    }
}

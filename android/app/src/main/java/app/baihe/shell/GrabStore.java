package app.baihe.shell;

import java.util.ArrayList;
import java.util.List;

/**
 * The saved queue and history are the single copy, read fresh by every screen that shows or
 * changes them, so Grab and the history page never disagree about what is waiting.
 */
final class GrabStore {
    private static final Object LOCK = new Object();
    private static final String KEY_QUEUE = "queue";
    private static final String KEY_HISTORY = "history";
    /** Kept apart from the history, so Clear history and its 50-row cap don't make a series run grab chapters again. */
    private static final String KEY_DONE = "done_chapters";
    private static final String KEY_DONE_FORGOTTEN = "done_forgotten_at";

    private GrabStore() {}

    static List<GrabQueue.Item> queue(android.content.SharedPreferences prefs) {
        synchronized (LOCK) {
            return GrabQueue.parseQueue(prefs.getString(KEY_QUEUE, ""));
        }
    }

    static List<GrabQueue.Done> history(android.content.SharedPreferences prefs) {
        synchronized (LOCK) {
            return GrabQueue.parseHistory(prefs.getString(KEY_HISTORY, ""));
        }
    }

    /** False when the chapter is already waiting or the queue is full. */
    static boolean add(android.content.SharedPreferences prefs, GrabQueue.Item item) {
        synchronized (LOCK) {
            List<GrabQueue.Item> before = GrabQueue.parseQueue(prefs.getString(KEY_QUEUE, ""));
            List<GrabQueue.Item> after = GrabQueue.withItem(before, item);
            if (after == before) return false;
            prefs.edit().putString(KEY_QUEUE, GrabQueue.queueJson(after)).apply();
            return true;
        }
    }

    static void remove(android.content.SharedPreferences prefs, String url) {
        synchronized (LOCK) {
            prefs.edit().putString(KEY_QUEUE, GrabQueue.queueJson(GrabQueue.withoutUrl(GrabQueue.parseQueue(prefs.getString(KEY_QUEUE, "")), url))).apply();
        }
    }

    /** The first waiting chapter, taken off the queue; null when none is waiting. */
    static GrabQueue.Item take(android.content.SharedPreferences prefs) {
        synchronized (LOCK) {
            List<GrabQueue.Item> waiting = GrabQueue.parseQueue(prefs.getString(KEY_QUEUE, ""));
            if (waiting.isEmpty()) return null;
            prefs.edit().putString(KEY_QUEUE, GrabQueue.queueJson(new ArrayList<>(waiting.subList(1, waiting.size())))).apply();
            return waiting.get(0);
        }
    }

    /** Puts back a chapter whose grab found no connection, so starting the queue again begins with it. */
    static void putBack(android.content.SharedPreferences prefs, GrabQueue.Item item) {
        synchronized (LOCK) {
            prefs.edit().putString(KEY_QUEUE, GrabQueue.queueJson(GrabQueue.withFirst(GrabQueue.parseQueue(prefs.getString(KEY_QUEUE, "")), item))).apply();
        }
    }

    static void record(android.content.SharedPreferences prefs, GrabQueue.Done done) {
        synchronized (LOCK) {
            prefs.edit().putString(KEY_HISTORY, GrabQueue.historyJson(GrabQueue.withDone(GrabQueue.parseHistory(prefs.getString(KEY_HISTORY, "")), done))).apply();
        }
    }

    static java.util.Set<String> doneChapters(android.content.SharedPreferences prefs) {
        synchronized (LOCK) {
            return SeriesRun.doneKeys(prefs.getString(KEY_DONE, ""));
        }
    }

    static void markDone(android.content.SharedPreferences prefs, String url) {
        synchronized (LOCK) {
            prefs.edit().putString(KEY_DONE, SeriesRun.withDone(prefs.getString(KEY_DONE, ""), url)).apply();
        }
    }

    /** The history rows a series run may still count as finished: those after the last "Forget finished chapters". */
    static List<GrabQueue.Done> doneHistory(android.content.SharedPreferences prefs) {
        synchronized (LOCK) {
            return SeriesRun.since(GrabQueue.parseHistory(prefs.getString(KEY_HISTORY, "")), prefs.getLong(KEY_DONE_FORGOTTEN, 0));
        }
    }

    static void forgetDone(android.content.SharedPreferences prefs) {
        synchronized (LOCK) {
            prefs.edit().remove(KEY_DONE).putLong(KEY_DONE_FORGOTTEN, System.currentTimeMillis()).apply();
        }
    }

    static void clearHistory(android.content.SharedPreferences prefs) {
        synchronized (LOCK) {
            prefs.edit().putString(KEY_HISTORY, "[]").apply();
        }
    }

    /** Puts back a history that Clear history just emptied. */
    static void restoreHistory(android.content.SharedPreferences prefs, List<GrabQueue.Done> entries) {
        synchronized (LOCK) {
            prefs.edit().putString(KEY_HISTORY, GrabQueue.historyJson(entries)).apply();
        }
    }

    /** Forgets these chapters (by SeriesRun.key) so a grab reads them anew: their finished marks and history rows go. */
    static void forget(android.content.SharedPreferences prefs, java.util.Set<String> keys) {
        if (keys.isEmpty()) return;
        synchronized (LOCK) {
            prefs.edit().putString(KEY_DONE, GrabClear.withoutDone(prefs.getString(KEY_DONE, ""), keys))
                    .putString(KEY_HISTORY, GrabQueue.historyJson(
                            GrabClear.withoutRows(GrabQueue.parseHistory(prefs.getString(KEY_HISTORY, "")), keys))).apply();
        }
    }
}

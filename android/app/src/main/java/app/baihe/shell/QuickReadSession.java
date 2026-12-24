package app.baihe.shell;

import java.util.ArrayList;
import java.util.List;

/** The pages of the Quick read now open, shared between the grab that fills it and the reader showing it. */
final class QuickReadSession {
    private static final List<String> names = new ArrayList<>();
    private static boolean complete = true;
    // Counts Quick reads, so work started in one can tell that another has begun.
    private static int generation;
    private static boolean abandoned;
    private static boolean cancelled;
    // The reader was left while the grab was still running: the grab carries on without it.
    private static boolean detached;
    // A finished chapter whose reader was closed: its pages stay until the next Quick read starts.
    private static boolean kept;
    private static String summary = "";
    private static String title = "";
    // Pages the grab will send, for "12 of 54 ready"; 0 while not known yet.
    private static int total;
    private static Runnable cancelHook;
    private static Runnable listener;
    private static Runnable detachHook;
    // Reading ahead: what fetches the chapter after this one, and the first page of the newest chapter.
    private static Runnable nextHook;
    private static int newestFrom;
    private static final int PAGES_BEFORE_END = 3;

    private QuickReadSession() {}

    static synchronized void begin() {
        generation++;
        names.clear();
        complete = false;
        abandoned = false;
        cancelled = false;
        detached = false;
        kept = false;
        summary = "";
        title = "";
        total = 0;
        nextHook = null;
        newestFrom = 0;
    }

    static synchronized int generation() {
        return generation;
    }

    /** More pages are on their way (a chapter, or the next part of one). */
    static synchronized void addTotal(int pages) {
        total += pages;
    }

    static synchronized int total() {
        return total;
    }

    /** Offers the chapter after a finished one; the reader takes it up once the last pages are near. */
    static synchronized void offerNext(Runnable hook) {
        if (!complete || abandoned || cancelled) return;
        nextHook = hook;
        notifyListener();
    }

    /**
     * The reader reports the last page on screen. The offered chapter is fetched once, and only
     * after the reader has reached the newest chapter: otherwise a run of very short chapters
     * would keep fetching, and spending, with nobody reading.
     */
    static void reached(int lastVisiblePage) {
        Runnable hook;
        synchronized (QuickReadSession.class) {
            if (nextHook == null || !complete || abandoned || cancelled) return;
            if (lastVisiblePage < startNextAt()) return;
            hook = nextHook;
            nextHook = null;
        }
        hook.run();
    }

    /**
     * The page from which the next chapter is fetched: past the middle of the newest chapter, so a
     * long one is translated while it is still being read, or three pages from its end if that is
     * sooner. Never before the newest chapter's own first page.
     */
    private static int startNextAt() {
        int pages = names.size() - newestFrom;
        return Math.max(newestFrom, Math.min(names.size() - PAGES_BEFORE_END, newestFrom + pages / 2 + 1));
    }

    /** The next chapter is on its way: its pages join the ones already open. */
    static synchronized void resume() {
        if (abandoned || cancelled) return;
        complete = false;
        newestFrom = names.size();
        notifyListener();
    }

    /** What stopping the grab does (tell the server, end the batches); set while the grab runs. */
    static synchronized void onCancel(Runnable hook) {
        cancelHook = hook;
    }

    /** Cancel from the reader: the pages already read stay on screen, the rest are not fetched. */
    static void cancel() {
        Runnable hook;
        synchronized (QuickReadSession.class) {
            cancelled = true;
            complete = true;
            nextHook = null;
            hook = cancelHook;
            notifyListener();
        }
        if (hook != null) hook.run();
    }

    static synchronized void add(String name) {
        names.add(name);
        notifyListener();
    }

    static synchronized void finish() {
        complete = true;
        notifyListener();
    }

    /** Ends the grab and leaves its closing line under the pages, so a stop is never silent. */
    static synchronized void finish(String closingLine) {
        summary = closingLine == null ? "" : closingLine;
        finish();
    }

    /** What the chapter is called, for a copy saved to the phone. */
    static synchronized void setTitle(String name) {
        title = name == null ? "" : name;
    }

    static synchronized String title() {
        return title;
    }

    static synchronized String summary() {
        return summary;
    }

    /**
     * The reader was left mid-grab. The grab keeps sending and the server keeps translating, so
     * the chapter is ready when the reader is opened again; only Cancel stops it. The pages stay
     * on the phone until the next Quick read starts.
     */
    static boolean detach() {
        Runnable hook;
        synchronized (QuickReadSession.class) {
            if (complete || abandoned || cancelled) return false;
            detached = true;
            listener = null;
            nextHook = null;
            hook = detachHook;
        }
        if (hook != null) hook.run();
        return true;
    }

    /**
     * The reader was closed on a chapter that had already finished: its pages are kept so the
     * reader can be opened again. False when there is nothing worth keeping (cancelled, abandoned, empty).
     */
    static synchronized boolean keep() {
        if (!complete || abandoned || cancelled || names.isEmpty()) return false;
        kept = true;
        listener = null;
        nextHook = null;
        return true;
    }

    /** What Grab does when the reader is left mid-grab (shows that it is still working); null to forget it. */
    static synchronized void onDetach(Runnable hook) {
        detachHook = hook;
    }

    /** The reader is open again on this session. */
    static synchronized void attach() {
        detached = false;
    }

    static synchronized boolean isDetached() {
        return detached && !complete;
    }

    /** Whether there are pages from a Quick read the reader was left on (running or finished), to open again. */
    static synchronized boolean hasPages() {
        return (detached || kept) && !names.isEmpty() && !abandoned && !cancelled;
    }

    /** The reader was closed with nothing left to wait for: its pages are dropped. */
    static void abandon() {
        Runnable hook = null;
        synchronized (QuickReadSession.class) {
            // Only a reader that cannot be left running (the grab is already stopped) gets here
            // with work outstanding; a running grab is detached instead.
            if (!complete) hook = cancelHook;
            abandoned = true;
            detached = false;
            kept = false;
            complete = true;
            names.clear();
            summary = "";
            listener = null;
            nextHook = null;
        }
        if (hook != null) hook.run();
    }

    static synchronized boolean isAbandoned() {
        return abandoned || cancelled;
    }

    static synchronized boolean isComplete() {
        return complete;
    }

    static synchronized List<String> snapshot() {
        return new ArrayList<>(names);
    }

    static synchronized void listen(Runnable onChange) {
        listener = onChange;
    }

    private static void notifyListener() {
        if (listener != null) listener.run();
    }
}

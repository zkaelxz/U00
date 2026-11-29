package app.baihe.shell;

import java.util.ArrayList;
import java.util.List;

/** Releases the pages of one batch in the order they were sent, though the PC finishes them in any order. */
final class BatchOrder<T> {
    private final java.util.Map<String, Integer> slotOf = new java.util.HashMap<>();
    private final boolean[] arrived;
    // Slots whose own page came back, as against ones only marked as covered or repeated.
    private final boolean[] answered;
    private final Object[] held;
    private int next;
    private int outOfOrder;

    BatchOrder(List<String> keysInSentOrder) {
        arrived = new boolean[keysInSentOrder.size()];
        answered = new boolean[keysInSentOrder.size()];
        held = new Object[keysInSentOrder.size()];
        // A key sent twice is answered once; its repeat must not hold the rest back.
        for (int i = 0; i < keysInSentOrder.size(); i++) {
            if (slotOf.putIfAbsent(keysInSentOrder.get(i), i) != null) arrived[i] = true;
        }
    }

    /**
     * A page came back under {@code key}; {@code alsoCovers} are the keys of slices the PC joined into it,
     * which never come back on their own. {@code item} may be null for a page with nothing to show.
     * Returns what can now be released, in sent order. A key that was not sent is released at once.
     */
    @SuppressWarnings("unchecked")
    synchronized List<T> arrive(String key, List<String> alsoCovers, T item) {
        List<T> out = new ArrayList<>();
        Integer slot = slotOf.get(key);
        if (slot == null) {
            if (item != null) out.add(item);
            return out;
        }
        // Already shown (an answer repeated by a resend, or for a slice a joined chunk covered).
        if (slot < next) return out;
        for (int later = slot + 1; later < arrived.length; later++) {
            if (answered[later]) {
                outOfOrder++;
                break;
            }
        }
        arrived[slot] = true;
        answered[slot] = true;
        held[slot] = item;
        for (String covered : alsoCovers) {
            Integer other = slotOf.get(covered);
            if (other != null) arrived[other] = true;
        }
        while (next < arrived.length && arrived[next]) {
            if (held[next] != null) out.add((T) held[next]);
            held[next++] = null;
        }
        return out;
    }

    /** What is still held, in sent order, once the batch is over: a page that never came back must not hold the rest. */
    @SuppressWarnings("unchecked")
    synchronized List<T> flush() {
        List<T> out = new ArrayList<>();
        for (int i = next; i < held.length; i++) {
            if (held[i] != null) out.add((T) held[i]);
            held[i] = null;
        }
        next = held.length;
        return out;
    }

    /** Pages that came back after a page sent later than them. */
    synchronized int outOfOrder() {
        return outOfOrder;
    }
}

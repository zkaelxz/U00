package app.baihe.shell;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

import org.junit.Test;

public class QuickReadSessionTest {
    private int fetched;

    private void open(int pages) {
        QuickReadSession.begin();
        for (int i = 0; i < pages; i++) QuickReadSession.add("page-" + i + ".jpg");
        QuickReadSession.finish("Read " + pages + " pages");
        QuickReadSession.offerNext(() -> fetched++);
    }

    @Test
    public void onlyANewQuickReadChangesTheGeneration() {
        open(10);
        int first = QuickReadSession.generation();
        QuickReadSession.reached(9);
        QuickReadSession.resume();
        QuickReadSession.add("page-10.jpg");
        QuickReadSession.finish();
        assertEquals(first, QuickReadSession.generation());
        QuickReadSession.begin();
        assertTrue(first != QuickReadSession.generation());
    }

    @Test
    public void nextChapterIsFetchedOnceWhenTheLastPagesAreNear() {
        open(10);
        QuickReadSession.reached(5);
        assertEquals(0, fetched);
        QuickReadSession.reached(7);
        QuickReadSession.reached(9);
        assertEquals(1, fetched);
    }

    @Test
    public void aLongChapterStartsTheNextOnePastItsMiddle() {
        open(30);
        QuickReadSession.reached(15);
        assertEquals(0, fetched);
        QuickReadSession.reached(16);
        assertEquals(1, fetched);
    }

    @Test
    public void nothingIsFetchedWhileTheChapterIsStillArriving() {
        QuickReadSession.begin();
        QuickReadSession.add("page-0.jpg");
        QuickReadSession.offerNext(() -> fetched++);
        QuickReadSession.reached(0);
        assertEquals(0, fetched);
    }

    @Test
    public void aShortNextChapterWaitsUntilTheReaderReachesIt() {
        open(10);
        QuickReadSession.reached(9);
        QuickReadSession.resume();
        assertFalse(QuickReadSession.isComplete());
        QuickReadSession.add("page-10.jpg");
        QuickReadSession.finish("Read 1 page");
        QuickReadSession.offerNext(() -> fetched++);
        // Page 9 is within three of the end, but it belongs to the chapter before.
        QuickReadSession.reached(9);
        assertEquals(1, fetched);
        QuickReadSession.reached(10);
        assertEquals(2, fetched);
    }

    @Test
    public void cancelOrClosingTheReaderDropsTheOffer() {
        open(4);
        QuickReadSession.cancel();
        QuickReadSession.reached(3);
        open(4);
        QuickReadSession.abandon();
        QuickReadSession.reached(3);
        QuickReadSession.resume();
        assertEquals(0, fetched);
        assertTrue(QuickReadSession.isComplete());
    }

    @Test
    public void leavingTheReaderMidGrabDoesNotStopTheGrab() {
        int[] stopped = {0};
        QuickReadSession.begin();
        QuickReadSession.onCancel(() -> stopped[0]++);
        QuickReadSession.add("page-0.jpg");
        assertTrue(QuickReadSession.detach());
        assertTrue(QuickReadSession.isDetached());
        QuickReadSession.add("page-1.jpg");
        assertEquals(0, stopped[0]);
        assertFalse(QuickReadSession.isAbandoned());
        assertEquals(2, QuickReadSession.snapshot().size());
        QuickReadSession.finish("Read 2 pages");
        assertFalse(QuickReadSession.isDetached());
        assertTrue(QuickReadSession.hasPages());
    }

    @Test
    public void aFinishedChapterKeepsItsPagesWhenItsReaderClosesUntilTheNextOneStarts() {
        open(3);
        assertFalse(QuickReadSession.detach());
        assertTrue(QuickReadSession.keep());
        assertTrue(QuickReadSession.hasPages());
        assertEquals(3, QuickReadSession.snapshot().size());
        QuickReadSession.begin();
        assertFalse(QuickReadSession.hasPages());
    }

    @Test
    public void aCancelledOrEmptyChapterIsNotKept() {
        open(3);
        QuickReadSession.cancel();
        assertFalse(QuickReadSession.keep());
        QuickReadSession.begin();
        QuickReadSession.finish();
        assertFalse(QuickReadSession.keep());
        open(2);
        QuickReadSession.abandon();
        assertFalse(QuickReadSession.keep());
        assertFalse(QuickReadSession.hasPages());
    }

    @Test
    public void cancellingADetachedGrabStopsIt() {
        int[] stopped = {0};
        QuickReadSession.begin();
        QuickReadSession.onCancel(() -> stopped[0]++);
        QuickReadSession.add("page-0.jpg");
        QuickReadSession.detach();
        QuickReadSession.cancel();
        assertEquals(1, stopped[0]);
        assertTrue(QuickReadSession.isAbandoned());
    }

    @Test
    public void aFinishedChapterKeptAfterTheReaderClosesCanBeClosedForGood() {
        open(5);
        assertTrue(QuickReadSession.keep());
        assertTrue(QuickReadSession.hasPages());
        QuickReadSession.abandon();
        assertFalse(QuickReadSession.hasPages());
        assertTrue(QuickReadSession.snapshot().isEmpty());
    }
}

package app.baihe.shell;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

import org.junit.Test;

public class NovelReadSessionTest {
    @Test
    public void nextChapterIsOfferedOnlyWhenTheGrabSetOne() {
        NovelReadSession.begin(1);
        assertFalse(NovelReadSession.hasNext());
        int[] calls = {0};
        NovelReadSession.setNext(() -> calls[0]++);
        assertTrue(NovelReadSession.hasNext());
        NovelReadSession.openNext();
        assertEquals(1, calls[0]);
    }

    @Test
    public void aNewChapterDoesNotKeepTheLastOnesNextLink() {
        NovelReadSession.begin(1);
        NovelReadSession.setNext(() -> { });
        NovelReadSession.begin(2);
        assertFalse(NovelReadSession.hasNext());
        NovelReadSession.openNext();
    }

    @Test
    public void nextRunsOnlyOnceAndALateCloseOfAnOlderReaderLeavesTheNewChapterAlone() {
        NovelReadSession.begin(1);
        int[] calls = {0};
        NovelReadSession.setNext(() -> calls[0]++);
        NovelReadSession.openNext();
        NovelReadSession.openNext();
        assertEquals(1, calls[0]);

        int old = NovelReadSession.generation();
        NovelReadSession.begin(2);
        NovelReadSession.add("part");
        NovelReadSession.abandon(old);
        assertFalse(NovelReadSession.isStopped());
        assertEquals(1, NovelReadSession.snapshot().size());
    }
}

package app.baihe.shell;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Set;
import org.junit.Test;

public class GrabClearTest {
    private static GrabQueue.Done done(long at, String name, String url) {
        return new GrabQueue.Done(at, name, "sent all", url, true);
    }

    @Test
    public void thePickerListsEachChapterOnceNewestFirst() {
        List<GrabQueue.Done> history = Arrays.asList(done(1, "Old name", "https://site.test/s/owl/c1"),
                done(3, "Chapter 2", "https://site.test/s/owl/c2/"), done(2, "Again", "https://www.site.test/s/owl/c1?x=1"),
                done(4, "No address", ""));
        List<GrabClear.Choice> choices = GrabClear.choices(history);
        assertEquals(2, choices.size());
        assertEquals("Chapter 2", choices.get(0).name);
        assertEquals("Again", choices.get(1).name);
    }

    @Test
    public void aSeriesIsASiteAndTheFolderItsChaptersSitIn() {
        assertTrue(GrabClear.sameSeries("https://site.test/s/owl/c1", "https://www.site.test/s/owl/c9/"));
        assertFalse(GrabClear.sameSeries("https://site.test/s/owl/c1", "https://site.test/s/fox/c1"));
        assertFalse(GrabClear.sameSeries("https://site.test/c1", "https://site.test/c2"));
        assertFalse(GrabClear.sameSeries("", "https://site.test/s/owl/c1"));
    }

    @Test
    public void aChapterClearForgetsOnlyThatChapter() {
        Set<String> done = new LinkedHashSet<>(Arrays.asList("site.test/s/owl/c1", "site.test/s/owl/c2"));
        List<GrabQueue.Done> history = Arrays.asList(done(1, "a", "https://site.test/s/owl/c1"));
        Set<String> keys = GrabClear.keysToForget(Arrays.asList("https://site.test/s/owl/c1"), false, done, history);
        assertEquals(new LinkedHashSet<>(Arrays.asList("site.test/s/owl/c1")), keys);
    }

    @Test
    public void aSeriesClearForgetsEveryFinishedChapterOfItAndNoOtherTitle() {
        Set<String> done = new LinkedHashSet<>(Arrays.asList("site.test/s/owl/c1", "site.test/s/owl/c2", "site.test/s/fox/c1"));
        List<GrabQueue.Done> history = Arrays.asList(done(1, "a", "https://site.test/s/owl/c3"),
                done(2, "b", "https://site.test/s/fox/c7"));
        Set<String> keys = GrabClear.keysToForget(Arrays.asList("https://site.test/s/owl/c1"), true, done, history);
        assertEquals(new LinkedHashSet<>(Arrays.asList("site.test/s/owl/c1", "site.test/s/owl/c2", "site.test/s/owl/c3")), keys);
    }

    @Test
    public void forgottenChaptersLeaveTheDoneListAndTheHistoryButOthersStay() {
        Set<String> keys = new LinkedHashSet<>(Arrays.asList("site.test/s/owl/c1"));
        String json = "[\"site.test/s/owl/c1\",\"site.test/s/owl/c2\"]";
        assertEquals("[\"site.test/s/owl/c2\"]", GrabClear.withoutDone(json, keys));
        List<GrabQueue.Done> kept = GrabClear.withoutRows(new ArrayList<>(Arrays.asList(
                done(1, "gone", "https://site.test/s/owl/c1/"), done(2, "stays", "https://site.test/s/owl/c2"))), keys);
        assertEquals(1, kept.size());
        assertEquals("stays", kept.get(0).name);
    }

    @Test
    public void cacheLineNamesSizePagesAndAge() {
        assertEquals("Quick read cache on the PC: 340 MB in 52 pages, the oldest 6 days old.",
                GrabClear.cacheLine(340L * 1024 * 1024, 52, 6));
        assertEquals("The PC keeps no finished pages.", GrabClear.cacheLine(0, 0, 0));
    }

    @Test
    public void typedDaysMustBeWholeAndInRange() {
        assertEquals(7, GrabClear.parseDays(" 7 "));
        assertEquals(-1, GrabClear.parseDays("abc"));
        assertEquals(-1, GrabClear.parseDays("-1"));
        assertEquals(-1, GrabClear.parseDays("4000"));
        assertEquals(-1, GrabClear.parseDays(null));
    }
}
